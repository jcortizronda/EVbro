# Installing EVbro step by step (no Docker knowledge needed)

*Versión en español: [docs/instalacion.md](../instalacion.md).*

This guide is for anyone who wants **EVbro, your car's companion**, at home and has never set up a server. There is nothing to compile and no code to touch: EVbro ships as a ready-made **image** and starts from two files. If something does not go as described, copy the error message as is and ask in the repository ([github.com/jcortizronda/EVbro](https://github.com/jcortizronda/EVbro)).

Estimated time: 20 minutes the first time.

## 1. What you need

- **A computer that is always on** at home: a mini PC, a Raspberry Pi 4 or 5 (64-bit), a NAS with Docker or a virtual machine. 1 GB of RAM and 2 GB of free disk are plenty. EVbro uses about 300 MB of memory.
- A **Raspberry Pi 3B** (1 GB) will do for one or two cars, only with the 64-bit system, preferably with an SSD over USB instead of the SD card and some *swap*; it is slower than a Pi 4 or 5.
- **64-bit Linux** on it (Debian, Ubuntu, Raspberry Pi OS (64-bit)…). On a Raspberry Pi, `dpkg --print-architecture` must say `arm64`: if it says `armhf`, the system is the 32-bit one (even if `uname -m` says `aarch64`) and EVbro does not run on it; write the 64-bit one with *Raspberry Pi Imager*. It also runs on Windows or Mac with *Docker Desktop*, but this guide assumes Linux because that is what a home server usually runs.
- **Your official Ebro app account** (phone, password and remote-control PIN). EVbro talks to the car through that account.
- Optional but recommended: a **domain** pointing to your home and HTTPS (section 7). Without HTTPS everything works inside your network; phone notifications and fingerprint sign-in require HTTPS.

EVbro is **two programs** that start together: the application and its database (PostgreSQL). Both are prepared in the `docker-compose.yml` file; you do not install or configure the database yourself. Data lives in two Docker "volumes" (the database and the files: invoices, photos, keys) that survive restarts and updates.

## 2. Install Docker

On the server, open a terminal (or connect over SSH) and run, one line at a time:

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

Log out and back in so the second command takes effect. Check that it works:

```bash
docker compose version
```

It should answer something like `Docker Compose version v2.x`. If it says "command not found", Docker did not install properly: run the first command again and read what it says.

### The quick way: one script

With Docker working, the `instalar.sh` script does sections 3, 4 and 5 and steps 1 and 2 of section 6 for you:

```bash
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/instalar.sh
bash instalar.sh --en
```

It asks four questions: who runs the server and a contact e-mail (both shown in your server's legal notice), the time zone (Enter keeps the one in brackets) and whether you want to open the admin console from another computer at home (the usual choice when the server has no screen). It makes both keys, puts everything in `~/evbro`, starts EVbro and offers a nightly backup. When it finishes it gives you the console's address, the **setup code** and the app's address, and shows the encryption key `ENCRYPTION_KEY`: **keep it somewhere other than the server** (in your password manager). Carry on with section 6 from step 3.

If it stops, it tells you why and what to do; once fixed, run `bash instalar.sh --en` again and it carries on where it stopped. It never touches an installation that already works: that is what `actualizar.sh` is for (section 11). If you would rather do it by hand, carry on with section 3.

## 3. Download the two EVbro files

```bash
mkdir -p ~/evbro && cd ~/evbro
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/docker-compose.yml
curl -fsSL  https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/.env.example -o .env
```

You now have `docker-compose.yml` (leave it alone) and `.env` (the configuration, which you will edit) in `~/evbro`.

## 4. Configure `.env` (the minimum)

Open the file with a simple editor:

```bash
nano .env
```

Change **only these lines**; leave the rest as it is:

| Line | What to put | Why |
| :--- | :--- | :--- |
| `POSTGRES_PASSWORD=` | The output of `openssl rand -hex 24` (run it before opening `nano` and copy what it prints; letters and digits only: symbols such as `#`, `@` or `/` stop it from starting). **Do not change it later**: the database sets it on its first start | The internal database password; you will never type it |
| `ENCRYPTION_KEY=` | The output of `openssl rand -base64 32` (likewise: before opening `nano`) | Your Ebro password and PIN are encrypted with it. **Keep a copy outside the server** (password manager): if you lose it, you will have to connect the Ebro account again, and the documents, invoices and photos you uploaded can no longer be opened |
| `TIMEZONE=` | `Europe/Madrid` (or yours) | So scheduled charging and times come out right |
| `LEGAL_OPERATOR=` | Your name or "John's home" | Shown in your server's legal notice |
| `LEGAL_CONTACT=` | Your e-mail | Same |

Each value goes **right after the `=`, on the same line**, with no quotes and no line break. This is how the last three look once filled in, with your own data (the two keys go the same way: what each command printed, right after its `=`):

```
TIMEZONE=Europe/Madrid
LEGAL_OPERATOR=John's home
LEGAL_CONTACT=john@example.com
```

Save with `Ctrl+O`, Enter, and exit with `Ctrl+X`. Then run `chmod 600 .env`: the file holds the encryption key and the database password, and this way only your user can read it.

One warning:
- `WEB_PORT=8080` is the port EVbro will open on. If 8080 is already used by something else on that computer, change the number (for example `8081`).

## 5. Start

```bash
docker compose pull
docker compose up -d
```

The first time it downloads a few hundred MB from `ghcr.io/jcortizronda/evbro` (the application and PostgreSQL). With these two files nothing is compiled: the application is downloaded ready-made, and the commands with `--build` you may see in other documents are for people who have the whole source code, not for you. When it finishes, check that both containers are running:

```bash
docker compose ps
```

`evbro` and `evbro-db` must be listed, both with something like `Up 20 seconds (healthy)` in the `STATUS` column (for the first few seconds it says `health: starting`). If `evbro` keeps restarting (`Restarting`), see why with `docker compose logs --tail 50 app`.

The application's port is open to **the whole network** the computer is connected to (`0.0.0.0`): at home, any device on your network; on a rented server, the entire internet and without HTTPS. To restrict it, put `BIND_ADDRESS=127.0.0.1` in `.env` (only the server itself, what section 7 asks for) or `BIND_ADDRESS=` with the server's IP on your network, and run `docker compose up -d` again.

## 6. First start: the administrator and your user

EVbro has **two doors**:

- **The application** (port `WEB_PORT`, 8080 by default): the one you and whoever shares your cars use. This is the one published on the internet.
- **The admin console** (port 8082, local network only): accounts are created and the server is tuned from here. It is never published on the internet.

Steps:

1. **If the server has no screen**, first get the console ready to be opened from another computer: remove the `#` from the `ADMIN_BIND_ADDRESS` line in `.env` and put the server's IP on your network (the first one `hostname -I` prints; for example `ADMIN_BIND_ADDRESS=192.168.1.50`), and run `docker compose up -d` again. If you will use the browser on the server itself, skip this step.
2. Get the **setup code** from the log:
   ```bash
   docker compose logs app | grep "código de configuración"
   ```
   It changes every time EVbro starts: if you restart it before creating the administrator, get it again. If nothing comes out, wait half a minute and try again.
3. Open the console: on the server itself, `http://localhost:8082`; from another computer, `http://SERVER-IP:8082`.
4. Create the administrator with the code, a name and a password of at least 10 characters. The administrator **has no cars**: it only runs the server. The same form asks two questions you can change later: whether to use the **project's consumables catalogue** (online, recommended) or only your server's, and whether to send **anonymous reports** to help improve EVbro.
5. In the **Managers** tab press **Create manager**: that will be **your real user**, the one who owns the cars. Note the username and password.
6. Open the application: `http://SERVER-IP:8080` (or the port you set in `WEB_PORT`) and sign in with the manager.
7. Go to **More → Settings and account → Account → Connect** and enter the phone, password and PIN of the official Ebro app. Your cars appear within seconds and EVbro starts collecting data.

It is working. The rest of this guide is about getting the most out of it.

## 7. HTTPS and access from outside home (recommended)

Without HTTPS, EVbro is only comfortable at home, and the phone cannot receive alerts or use the fingerprint. The simplest way is to put **Caddy** in front: it obtains and renews certificates on its own. You need a domain (a free DuckDNS one works) pointing to your home's public IP and ports 80 and 443 forwarded in the router to the server.

1. Install Caddy on the same server: [caddyserver.com/docs/install](https://caddyserver.com/docs/install).
2. Edit `/etc/caddy/Caddyfile` and leave only this (with your domain; if you changed `WEB_PORT`, put that port instead of `8080`):
   ```caddyfile
   mycar.duckdns.org {
       request_body {
           max_size 20MB
       }
       reverse_proxy 127.0.0.1:8080 {
           header_up Host {host}
           header_up X-Real-IP {remote_host}
       }
   }
   ```
3. In EVbro's `.env` remove the `#` from the three lines of the "Behind an HTTPS reverse proxy" block (`COOKIE_SECURE=true`, `BIND_ADDRESS=127.0.0.1` so only Caddy sees port 8080, and `FORWARDED_ALLOW_IPS=172.16.0.0/12`), then restart: `docker compose up -d`.
4. Reload Caddy (`sudo systemctl reload caddy`) and open `https://mycar.duckdns.org`.

**Never publish port 8082** (the admin console) in the router or in Caddy.

## 8. Install EVbro on the phone

Open EVbro's address in Chrome (Android) or Safari (iPhone) and use **"Add to Home Screen"** (Chrome offers it on its own; on iPhone it is in the Share button). It opens full screen, like an app, and works offline with the latest data.

For alerts: **More → Settings and account → Alerts → Enable on this device**, then **Send a test**. Choose which alerts you want (geofences, charging, maintenance, tyre pressure, due dates…).

## 9. Sharing the car with someone else

In **More → Settings and account → Sharing → Add account** you create a user for your partner or a relative and choose what they can do with each car: view; view and edit; view and control; or view, edit and control. They cannot add cars or see your Ebro account. To give access to a **new manager with their own cars** (a friend with another Ebro), the administrator creates them in the console (**Managers → Create manager**) and hands over the username and password; that person signs in to the application with them and can change the password later.

## 10. Backups

Three things matter: the database, the files (invoices, photos, tokens) and `.env` (it holds the encryption key). The `backup.sh` script copies the three into `backups/`, checks each copy and deletes those older than 14 days; `restore.sh` puts them back. Download them once, next to the other files:

```bash
cd ~/evbro
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/backup.sh
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/restore.sh
bash backup.sh
```

Each backup is three files with the date: `evbro-db-DATE.sql.gz`, `evbro-data-DATE.tgz` and `env-DATE`. `DATE` is the day of the backup, for example `2026-12-01` (a second backup on the same day also carries the time: `2026-12-01-160000`). To have it done every night, add this line with `crontab -e` (as the same user that runs Docker):

```
0 4 * * * cd $HOME/evbro && bash backup.sh >> $HOME/evbro/backup.log 2>&1
```

`backups/` is on the same computer: if the disk breaks, it goes with it. Now and then, copy that folder to another disk or to the cloud.

**Restoring a backup.** What was written after the backup is lost. Before touching anything, the script keeps the current database in `backups/pre-restore-*.sql.gz` and, if anything fails, says how to load it back. The encryption key in `.env` must be the backup's; if it is not, it stops (copy `backups/env-DATE` to `.env` first). Replace `DATE` with the date of your files (for example `2026-12-01`):

```bash
cd ~/evbro
bash restore.sh DATE                 # says what it would do, touches nothing
bash restore.sh DATE --data --yes    # the database and the files
```

On a new server: install EVbro (sections 2 to 5) with the backup's `.env` (`env-DATE`), put the three files in `~/evbro/backups/`, download `restore.sh` and run the second command. If the backup comes from an older version, the app brings the database up to date on its own when it starts.

**By hand**, without the script, loading a database backup is this (section 11 uses it too):

```bash
cd ~/evbro
docker compose stop app
docker compose exec -T db dropdb -U evbro evbro && docker compose exec -T db createdb -U evbro evbro
gunzip -c backups/evbro-db-DATE.sql.gz | docker compose exec -T db psql -q -U evbro -v ON_ERROR_STOP=1 evbro > /dev/null
docker compose up -d
```

To **export your data** from the app itself (without touching the server): **More → Settings and account → Account → Your data → Download everything (ZIP)**. That ZIP can be imported into another EVbro server.

**Changing the encryption key.** If you think someone may have seen your `ENCRYPTION_KEY` (a `.env` copied where it should not be, a lost backup), the `rotate-key.sh` script replaces it with a new one and re-encrypts with it everything that was encrypted, in the database and in the files. It needs the current key: it is no use if you have lost it (section 12). Without options it only simulates, with EVbro running, and says what it would encrypt; with `--yes` it does it: stops EVbro, copies the database, the files and `.env` to `backups/`, re-encrypts, writes the new key to `.env` and starts again. It takes a few minutes and, if it is cut short, running the same command again finishes it (do not delete the `.rotate-key.pending` file meanwhile: it holds the new key). When it ends, note the new key of `.env` somewhere outside the server: earlier backups are still encrypted with the old one.

```bash
cd ~/evbro
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/rotate-key.sh
bash rotate-key.sh          # simulates: changes nothing
bash rotate-key.sh --yes    # changes the key
```

## 11. Updating

**The usual way**, whenever you want to update (EVbro tells you in **Settings → System** when there is a new version):

```bash
cd ~/evbro
bash actualizar.sh
```

Before that, look in [CHANGELOG.md](https://github.com/jcortizronda/EVbro/blob/main/CHANGELOG.md) at what the new version brings: if it has a **Cambios incompatibles** section (breaking changes), follow its steps first. If you installed with `instalar.sh` you already have the script ("actualizar" is Spanish for "update"; its messages are in Spanish); if you installed by hand, download it once:

```bash
cd ~/evbro
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/actualizar.sh
```

`actualizar.sh` does, in order:

1. A backup of the database in `backups/`, checked. If it fails, it stops there. It keeps the latest 5.
2. Downloads the new version, starts it and waits until EVbro answers.
3. Tells you which version you had and which one you have now, where the backup is and how to go back to the previous one if something is wrong.
4. If GitHub has a newer version of `actualizar.sh` itself, it tells you, with the command to download it. It does not replace itself: the update brings a new EVbro, but this file is the one you downloaded.

If the Ebro cloud gives no data at that moment, it says so in a note and takes the update as good: that is no reason to go back. If it says EVbro does not answer, look at `docker compose logs --tail 50 app` before going back to the previous version. Your data (in Docker's volumes) and your settings (`.env`) are not touched.

**It never updates on its own**: you run it when you want. The notice in **Settings → System** (managers only, in the **Version** card) comes from a question the server asks GitHub, at most once a day, about the latest published version. It is anonymous: it carries nothing about you or your car, and GitHub only sees your server's IP. If you do not want it, put `UPDATE_CHECK=false` in `.env` and run `docker compose up -d`.

### If you installed version 0.1.0 (once)

0.1.0 was the first copy published and carried no version number. To go from it to the current one:

1. **Make a backup** (section 10) and check that it ends with «ok».
2. **The car's raw readings are now kept for 90 days by default; in 0.1.0 it was 365.** To keep the ones older than 90 days, **before updating** open the console, **Server → Stored history**, put the days you want in “Raw car data (days)” and press **Save**. Otherwise the first daily clean-up deletes them. Trips, charges, refuels, maintenance and expenses keep their own copy and are not touched.
3. **Download `actualizar.sh` and the new `docker-compose.yml`** (the old one stays as `docker-compose.yml.previous`; if you had changed something in it, do it again in the new one):
   ```bash
   cd ~/evbro
   curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/actualizar.sh
   cp docker-compose.yml docker-compose.yml.previous
   curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/docker-compose.yml
   ```
4. **Update:** `bash actualizar.sh`.

No new key or password is needed: keep your `ENCRYPTION_KEY`. Open sessions stay valid and you do not have to connect the Ebro account again: on start, the new version keeps its session encrypted in the database, and encrypts the account's phone number too. An Ebro account you had disconnected loses the password and PIN it kept. At the end, `actualizar.sh` will call the version you had «desconocida» (unknown), with commit `d8a7a6f` (or another commit of 0.1.0): that is 0.1.0. The steps it gives to go back do not work for 0.1.0, whose image can no longer be downloaded: keep the backup from step 1 until you have checked that everything works and, if something fails, open an issue. If you used a copy of the repository made with `git clone`, clone it again into another folder: the history starts afresh at 2026.12.1 and `git pull` does not work.

If you skip step 3, the update works all the same and `actualizar.sh` reminds you at the end how to replace the file: the new one carries the in-memory folder where EVbro now keeps the Ebro account's session, and options the old one does not pass to EVbro (without it, what you add to `.env`, such as `NOMINATIM_CONTACT` or `UPDATE_CHECK=false`, has no effect). From now on, when `CHANGELOG.md` says `docker-compose.yml` changes, download it the same way before `bash actualizar.sh`.

### By hand, or staying on one version

Without the script, it is this (with the backup of section 10 first: an update cannot be undone on its own; the database updates itself on start):

```bash
cd ~/evbro
docker compose pull && docker compose up -d
```

To stay on a specific version, put the line `EVBRO_TAG=` with the version in `.env` (for example `EVBRO_TAG=2026.12.1`, without a `v`; yours is shown in Settings → System and the available ones in `CHANGELOG.md`), or `sha-` and the first 7 characters of a commit. While that line holds the version already running (as after going back with the steps `actualizar.sh` gives), `actualizar.sh` says so and changes nothing: delete the line to follow the newest (`latest`) again.

### When the PostgreSQL version changes

`docker-compose.yml` pins the database to PostgreSQL 16 (`postgres:16-alpine`, supported until November 2028). The day the file moves to 17, the database **will not start** on the data of 16 (the log of `evbro-db` will say the files belong to another version): a major PostgreSQL version does not read another one's data, and it has to be carried over with a dump. That day `CHANGELOG.md` will say so under **Cambios incompatibles** (breaking changes). The way will be this one (it has not been needed yet): read it then together with that version's notes.

1. **Still with the old file**, make the backup of section 10 (`bash backup.sh`) and check that it ends with «ok».
2. Stop everything: `docker compose down` (without `-v`).
3. Keep the old volume in another one, in case you need to go back, and delete the original:
   ```bash
   docker volume create evbro_pg16_copy
   docker run --rm -v evbro_evbro_postgres_data:/from -v evbro_pg16_copy:/to alpine cp -a /from/. /to/
   docker volume rm evbro_evbro_postgres_data
   ```
4. Download the new `docker-compose.yml` and start only the database, which is created empty with the new version: `docker compose pull && docker compose up -d db`.
5. Load the database backup with the "By hand" commands of section 10 (the files volume does not change).

To go back: `docker compose down`, delete `evbro_evbro_postgres_data`, copy `evbro_pg16_copy` into it again (the command of step 3 the other way round), put the previous `docker-compose.yml` back and `docker compose up -d`. When everything has worked for a few days, `docker volume rm evbro_pg16_copy`.

## 12. If something fails

| Symptom | What to check |
| :--- | :--- |
| On starting: `failed to read .env: line N: unexpected character "@" in variable name` | On line N of `.env` the e-mail is not after its `=`: it was left alone on a line, or the `=` is missing. It must be a single line, `LEGAL_CONTACT=you@example.com` (section 4). The same message with another character (`"|"`, a space…) means the same: a line that does not start with `NAME=` |
| `evbro` keeps restarting and the log speaks of the database or the password | `POSTGRES_PASSWORD` has symbols (`@`, `#`, `/`…): letters and digits only. If the database was already created with another one, put that one back, or start from scratch (last row) |
| `docker compose pull` says `manifest unknown`, `not found` or `no matching manifest` | The version in `EVBRO_TAG` in `.env` does not exist (the available ones are in `CHANGELOG.md`; remove the line to go back to `latest`), or the computer's system is 32-bit (the message says `linux/arm/v7` or `linux/arm/v6`; `dpkg --print-architecture` says `armhf`): EVbro needs a 64-bit one (section 1) |
| The map is grey (only the car shows) and the browser console shows map addresses like `…/{z/2028/1498.png}` | It happens with some old versions of Docker Compose, such as the one in Synology's Container Manager, and a `docker-compose.yml` from before 19-12-2026. Delete the two lines `MAP_TILE_URL=…` and `MAP_TILE_FALLBACK_URL=…` from `docker-compose.yml` (or replace it with the new one, section 11) and run `docker compose up -d`. Then clear the site's data in the browser so it loads the new page |
| The page does not open | `docker compose ps` (are both containers there?) and `docker compose logs --tail 50 app` |
| "Could not sign in" when connecting the Ebro account | The phone goes **without the country code**, which goes in its own field (34 for Spain). The password is the one of the official app; someone who always signs in with a code by SMS may have no password on their Ebro account: it needs one before connecting it. If the official app asked for SMS verification recently, wait a few minutes |
| Data does not refresh | EVbro queries the cloud every hour with the car parked and every minute while driving; it does not wake the car. **Settings → Connections → Car channel** must say "Listening"; if it says it stopped because another app uses the account, close the other app and press **Reconnect**. If the official app is open on the phone, the cloud keeps only one live connection: the last one in |
| No alerts on the phone | HTTPS is needed (section 7) and they must be enabled on that device (section 8) |
| I lost `ENCRYPTION_KEY` | `rotate-key.sh` (section 10) is no use here: it needs the old key. Put a new one in `.env`, start, and connect the Ebro account again in Settings → Account. What was encrypted with the old key cannot be recovered: the Ebro account, the connection passwords (MQTT, Traccar, Telegram…) and the uploaded **documents, invoices and photos**, which have to be uploaded again. Trips, charges, expenses and the rest of the history stay |
| I want to start over | `docker compose down -v` deletes **everything** (database and files). Without `-v` it only stops the containers |

## 13. Connect Home Assistant (optional)

EVbro can send your cars to Home Assistant over MQTT: they show up on their own, with their sensors (battery, range, doors, lock, charging…) and buttons to send them orders. No need to touch `.env`: each manager connects it from the app.

1. **In Home Assistant, an MQTT server.** The simplest is the **Mosquitto broker** add-on (Settings → Add-ons → Add-on store → "Mosquitto broker" → Install → Start). If your Home Assistant has no add-ons (installed with Docker, for example), any MQTT server will do, such as Mosquitto in its own container. Then, in **Settings → Devices & services**, add the **MQTT** integration if it does not appear on its own.
2. **A user for EVbro.** With the Mosquitto add-on, a Home Assistant user will do: Settings → People → Users → Add user (for example `evbro`, with its password).
3. **In EVbro:** **More → Settings and account → Connections → Home Assistant (MQTT)**. Fill in **Broker** (Home Assistant's IP, for example `192.168.1.10`), **Port** (`1883`), **Username** and **Password** from step 2. Leave **Home Assistant discovery** and **Enabled** ticked, press **Test connection** and then **Save**.
4. **In Home Assistant:** Settings → Devices & services → MQTT shows one device per car.

Worth knowing:
- **Opening the car from Home Assistant** comes off. It is turned on in that same screen, with **Let Home Assistant open the car**, and it asks for the PIN.
- **If you used the Ebro integration for Home Assistant**, remove it first: the entities have the same names and would show up twice (with "_2"). Besides, both use the single live connection the cloud allows per account; if another app takes it, EVbro stops and comes back with **Reconnect** (Settings → Connections → Car channel).
- **Home Assistant on the same home network** works as it is. If you set `ALLOW_PRIVATE_LINKS=false` in `.env`, only public addresses are accepted.
- **For the whole server**, without the app, there are the `MQTT_…` lines in the optional block of `.env.example`.

What the server stores and who sees it: the `/legal` page of your installation.
