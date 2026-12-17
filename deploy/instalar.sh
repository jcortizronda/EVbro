#!/usr/bin/env bash
# Installs EVbro from the public image in one command, for someone who has never run a server (docs/instalacion.md, «La forma
# rápida»). It does what sections 3 to 6 and 10 of the guide do by hand, and needs no copy of the source code:
#   curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/instalar.sh && bash instalar.sh
# 1. checks Docker (installed, usable without sudo, a 64-bit system)
# 2. downloads docker-compose.yml, .env.example (as .env) and the scripts the guide uses (actualizar, backup, restore, rotate-key)
#    into ~/evbro (EVBRO_DIR)
# 3. writes .env: both keys made here at random, and the four answers it asks for (who runs the server, a contact e-mail, the
#    time zone, whether the admin console opens from another computer); a free port when 8080 is taken; readable by its owner only
# 4. docker compose pull + up -d, and waits for the app to answer
# 5. offers the nightly backup (a crontab line) and prints the setup code, the addresses to open and the key to keep elsewhere
# It never touches an installation that already runs (that is actualizar.sh's job); one whose first start failed (its app is not
# running) is resumed with the .env it already wrote. Spanish by default; English with --en (docs/en/install.md).
# EVBRO_RAW_BASE and EVBRO_IMAGE_OWNER (in the environment) let a test install from a local copy; nobody else needs them.
set -euo pipefail
umask 077

EN=0
for arg in "$@"; do
    case "$arg" in
        --en) EN=1 ;;
        --es) EN=0 ;;
        *) printf 'unknown option / opción desconocida: %s\n' "$arg" >&2; exit 2 ;;
    esac
done
DIR="${EVBRO_DIR:-$HOME/evbro}"
RAW="${EVBRO_RAW_BASE:-https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy}"
WAIT_SECONDS="${WAIT_SECONDS:-240}"
FILES="actualizar.sh backup.sh restore.sh rotate-key.sh"

m() { if [ "$EN" = 1 ]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi; }        # m "español" "English"
stop() {
    printf '\n' >&2
    if [ "$EN" = 1 ]; then printf 'NOT INSTALLED: %s\n' "$2" >&2; else printf 'NO SE HA INSTALADO: %s\n' "$1" >&2; fi
    exit 1
}
# ask <variable> <question es> <question en> <default>: one line from the person (Enter = the default)
# (its own variable has a name no caller uses: `printf -v` would otherwise set ask's local instead of the caller's)
ask() {
    local _ask_reply=""
    if [ "$EN" = 1 ]; then printf '%s' "$3"; else printf '%s' "$2"; fi
    [ -n "$4" ] && printf ' [%s]' "$4"
    printf ': '
    IFS= read -r _ask_reply || true
    _ask_reply="$(printf '%s' "$_ask_reply" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
    printf -v "$1" '%s' "${_ask_reply:-$4}"
}
yes_no() {      # yes_no <question es> <question en> <default s|n>: true for yes
    local yes_no_answer=""
    ask yes_no_answer "$1 (s/n)" "$2 (y/n)" "$3"
    case "$yes_no_answer" in [sSyY]*) return 0 ;; *) return 1 ;; esac
}
# set_env <NAME> <value>: replaces the line NAME=… of .env, or its commented-out example (# NAME=…), or adds it at the end. The value
# goes through the environment, so whatever the person typed is written as typed (awk -v would read its backslashes).
set_env() {
    NAME="$1" VALUE="$2" awk '
        BEGIN { done = 0 }
        !done && ($0 ~ "^" ENVIRON["NAME"] "=" || $0 ~ "^#[[:space:]]*" ENVIRON["NAME"] "=") { print ENVIRON["NAME"] "=" ENVIRON["VALUE"]; done = 1; next }
        { print }
        END { if (!done) print ENVIRON["NAME"] "=" ENVIRON["VALUE"] }
    ' .env > .env.new && mv .env.new .env
}
env_value() { sed -n "s/^[[:space:]]*$1=//p" .env | tail -n 1 | sed -e 's/[[:space:]]*$//'; }
port_taken() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
lan_ip() { hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | grep -v '^127\.' | head -n 1 || true; }
random_hex() { od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'; }

m "Instalación de EVbro" "EVbro installation"
m "--------------------" "------------------"

# ── 1. Docker ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
command -v curl >/dev/null 2>&1 || stop "falta la orden curl. Instálala con: sudo apt install curl" \
                                        "the curl command is missing. Install it with: sudo apt install curl"
command -v docker >/dev/null 2>&1 || stop "Docker no está instalado. Instálalo con estas dos órdenes, cierra la sesión, vuelve a entrar y ejecuta otra vez este guion:
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker \$USER" \
    "Docker is not installed. Install it with these two commands, log out, log back in and run this script again:
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker \$USER"
if ! docker info >/dev/null 2>&1; then
    stop "Docker está instalado pero tu usuario no puede usarlo. Ejecuta 'sudo usermod -aG docker \$USER', cierra la sesión, vuelve a entrar y ejecuta otra vez este guion (sin sudo). Si ya lo hiciste, puede que Docker esté parado: 'sudo systemctl start docker'." \
         "Docker is installed but your user cannot use it. Run 'sudo usermod -aG docker \$USER', log out, log back in and run this script again (without sudo). If you already did, Docker may be stopped: 'sudo systemctl start docker'."
fi
docker compose version >/dev/null 2>&1 || stop "a Docker le falta el complemento Compose. Instálalo con: sudo apt install docker-compose-plugin" \
                                               "Docker lacks the Compose plugin. Install it with: sudo apt install docker-compose-plugin"
ARCH="$(dpkg --print-architecture 2>/dev/null || uname -m)"
case "$ARCH" in
    amd64|x86_64|arm64|aarch64) ;;
    *) stop "este ordenador tiene un sistema de 32 bits ($ARCH) y EVbro necesita uno de 64 bits. En una Raspberry Pi, graba Raspberry Pi OS (64-bit) con Raspberry Pi Imager." \
            "this computer runs a 32-bit system ($ARCH) and EVbro needs a 64-bit one. On a Raspberry Pi, flash Raspberry Pi OS (64-bit) with Raspberry Pi Imager." ;;
esac

# ── 2. The folder and its files ───────────────────────────────────────────────────────────────────────────────────────────
mkdir -p "$DIR"
cd "$DIR"
RESUME=0
if [ -f .env ]; then
    if [ -f docker-compose.yml ] && [ -n "$(docker compose ps -q --status running app 2>/dev/null || true)" ]; then
        stop "EVbro ya está instalado en $DIR. Para actualizarlo: cd $DIR && bash actualizar.sh" \
             "EVbro is already installed in $DIR. To update it: cd $DIR && bash actualizar.sh"
    fi
    RESUME=1
    m "En $DIR ya hay un .env (de una instalación que no llegó a arrancar): sigo con él, sin preguntar de nuevo." \
      "There is already a .env in $DIR (from an installation that never started): carrying on with it, without asking again."
fi
m "1/4 Descargando los ficheros de EVbro en $DIR…" "1/4 Downloading EVbro's files into $DIR…"
fetch() { curl -fsSL "$RAW/$1" -o "$2.part" && mv "$2.part" "$2"; }
fetch docker-compose.yml docker-compose.yml || stop "no se ha podido descargar docker-compose.yml (¿hay internet en este ordenador?)." \
                                                    "docker-compose.yml could not be downloaded (does this computer reach the internet?)."
for f in $FILES; do
    fetch "$f" "$f" || stop "no se ha podido descargar $f." "$f could not be downloaded."
done
chmod 700 $FILES

# ── 3. .env ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
if [ "$RESUME" = 0 ]; then
    fetch .env.example .env || stop "no se ha podido descargar .env.example." ".env.example could not be downloaded."
    chmod 600 .env
    m "" ""
    m "2/4 Cuatro preguntas (Intro deja lo que va entre corchetes):" "2/4 Four questions (Enter keeps what is in brackets):"
    OPERATOR=""
    while [ -z "$OPERATOR" ]; do
        ask OPERATOR "  ¿Quién tiene este servidor? Sale en su aviso legal (tu nombre, o algo como «Casa de Juan»)" \
                     "  Who runs this server? It is shown in its legal notice (your name, or something like «John's home»)" ""
        [ -t 0 ] || break                              # without a terminal (a test) an empty answer stays empty
    done
    CONTACT=""
    while :; do
        ask CONTACT "  Tu correo, para que quien use tu servidor pueda escribirte sobre sus datos" \
                    "  Your e-mail, so whoever uses your server can write to you about their data" ""
        if [[ "$CONTACT" =~ ^[^[:space:]@]+@[^[:space:]@]+\.[^[:space:]@]+$ ]] || [ ! -t 0 ]; then break; fi
        m "    Eso no parece un correo (algo como nombre@ejemplo.com)." "    That does not look like an e-mail (something like name@example.com)."
    done
    ZONE="$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || true)"
    case "$ZONE" in ""|UTC|Etc/*) ZONE="Europe/Madrid" ;; esac
    while :; do
        ask TZ_ANSWER "  Zona horaria (para la carga programada y las horas)" "  Time zone (for scheduled charging and times)" "$ZONE"
        if [ ! -d /usr/share/zoneinfo ] || [ -f "/usr/share/zoneinfo/$TZ_ANSWER" ]; then break; fi
        m "    No conozco esa zona: se escribe como Europe/Madrid, Europe/Lisbon, Atlantic/Canary…" \
          "    Unknown zone: it is written like Europe/London, Europe/Lisbon, Europe/Madrid…"
    done
    IP="$(lan_ip)"
    ADMIN_IP=""
    if [ -n "$IP" ]; then
        if yes_no "  La consola de administración solo se abre en este ordenador. ¿Quieres abrirla desde otro de tu casa ($IP)?" \
                  "  The admin console only opens on this computer. Do you want to open it from another one at home ($IP)?" "s"; then
            ADMIN_IP="$IP"
        fi
    fi
    set_env POSTGRES_PASSWORD "$(random_hex 24)"
    set_env ENCRYPTION_KEY "$(head -c 32 /dev/urandom | base64 | tr -d '\n')"
    set_env TIMEZONE "$TZ_ANSWER"
    set_env LEGAL_OPERATOR "$OPERATOR"
    set_env LEGAL_CONTACT "$CONTACT"
    [ -n "$ADMIN_IP" ] && set_env ADMIN_BIND_ADDRESS "$ADMIN_IP"
    if port_taken 8080; then
        for p in $(seq 8081 8099); do
            if ! port_taken "$p"; then set_env WEB_PORT "$p"; break; fi
        done
        m "  El puerto 8080 ya lo usa otro programa: EVbro usará el $(env_value WEB_PORT)." \
          "  Port 8080 is already in use: EVbro will use $(env_value WEB_PORT)."
    fi
    chmod 600 .env
fi

# ── 4. Start ──────────────────────────────────────────────────────────────────────────────────────────────────────────────
m "" ""
m "3/4 Descargando EVbro y su base de datos (unos cientos de MB la primera vez)…" \
  "3/4 Downloading EVbro and its database (a few hundred MB the first time)…"
docker compose pull || stop "no se ha podido descargar la imagen de EVbro (¿sin internet?). Vuelve a ejecutar este guion: sigue donde lo dejó." \
                            "EVbro's image could not be downloaded (no internet?). Run this script again: it carries on where it stopped."
if ! docker compose up -d 2> >(tee up.err >&2); then
    # The usual reason on a computer that already runs other things: a port that something else has taken
    if grep -Eqi 'port is already allocated|address already in use|ports are not available|only one usage of each socket' up.err; then
        rm -f up.err
        stop "otro programa ya usa uno de los puertos de EVbro ($(env_value WEB_PORT) para la app, 8082 para la consola). Cambia WEB_PORT en $DIR/.env por otro número (por ejemplo 8081) y vuelve a ejecutar este guion." \
             "another program already uses one of EVbro's ports ($(env_value WEB_PORT) for the app, 8082 for the console). Change WEB_PORT in $DIR/.env to another number (8081, say) and run this script again."
    fi
    rm -f up.err
    stop "'docker compose up -d' ha fallado (mira el mensaje de arriba). Arréglalo y vuelve a ejecutar este guion." \
         "'docker compose up -d' failed (see the message above). Fix it and run this script again."
fi
rm -f up.err
m "4/4 Esperando a que EVbro arranque (hasta $((WAIT_SECONDS / 60)) min)…" "4/4 Waiting for EVbro to start (up to $((WAIT_SECONDS / 60)) min)…"
up=0
for _ in $(seq 1 $((WAIT_SECONDS / 3))); do
    if docker compose exec -T app curl -fs -o /dev/null http://localhost:8080/health >/dev/null 2>&1; then up=1; break; fi
    sleep 3
done
[ "$up" = 1 ] || stop "EVbro no responde. Mira el motivo con:  cd $DIR && docker compose logs --tail 50 app" \
                      "EVbro does not answer. See why with:  cd $DIR && docker compose logs --tail 50 app"
CODE=""
for _ in 1 2 3 4 5 6 7 8 9 10; do
    CODE="$(docker compose logs app 2>/dev/null | sed -n 's/.*(código de configuración): *\([^[:space:]]*\).*/\1/p' | tail -n 1)"
    [ -n "$CODE" ] && break
    sleep 3
done

# ── The nightly backup ────────────────────────────────────────────────────────────────────────────────────────────────────
m "" ""
CRON_LINE="0 4 * * * cd $DIR && bash backup.sh >> $DIR/backup.log 2>&1"
if command -v crontab >/dev/null 2>&1; then
    if crontab -l 2>/dev/null | grep -Fq "cd $DIR && bash backup.sh"; then
        m "La copia de seguridad de cada noche ya estaba programada." "The nightly backup was already scheduled."
    elif yes_no "¿Hago una copia de seguridad cada noche a las 4:00 en $DIR/backups?" \
                "Make a backup every night at 4:00 in $DIR/backups?" "s"; then
        { crontab -l 2>/dev/null || true; printf '%s\n' "$CRON_LINE"; } | crontab -
        m "  Programada. Copia de vez en cuando esa carpeta a otro disco o a la nube." \
          "  Scheduled. Now and then, copy that folder to another disk or to the cloud."
    fi
else
    m "Este ordenador no tiene cron: para las copias de seguridad, mira el apartado 10 de la guía." \
      "This computer has no cron: for backups, see section 10 of the guide."
fi

# ── What to do now ────────────────────────────────────────────────────────────────────────────────────────────────────────
PORT="$(env_value WEB_PORT)"; PORT="${PORT:-8080}"
ADMIN_AT="$(env_value ADMIN_BIND_ADDRESS)"
HOST_IP="${ADMIN_AT:-$(lan_ip)}"
ADMIN_PORT="$(env_value ADMIN_WEB_PORT)"; ADMIN_PORT="${ADMIN_PORT:-8082}"
if [ -n "$ADMIN_AT" ] && [ "$ADMIN_AT" != "127.0.0.1" ]; then CONSOLE="http://$ADMIN_AT:$ADMIN_PORT"; else CONSOLE="http://localhost:$ADMIN_PORT"; fi
m "" ""
m "==================================================================" "=================================================================="
m "EVbro está en marcha." "EVbro is running."
m "" ""
m "1. Abre la consola de administración: $CONSOLE" "1. Open the admin console: $CONSOLE"
if [ -n "$CODE" ]; then
    m "   Código de configuración: $CODE" "   Setup code: $CODE"
else
    m "   El código de configuración sale con:  cd $DIR && docker compose logs app | grep \"código de configuración\"" \
      "   Get the setup code with:  cd $DIR && docker compose logs app | grep \"código de configuración\""
fi
m "   Crea el administrador y, en «Gestores», tu cuenta de gestor (guía, apartado 6)." \
  "   Create the administrator and, in «Managers», your manager account (guide, section 6)."
m "2. Abre la app con tu gestor: http://${HOST_IP:-localhost}:$PORT" "2. Open the app with your manager: http://${HOST_IP:-localhost}:$PORT"
m "   y conecta tu cuenta de Ebro en Más → Ajustes y cuenta → Cuenta." "   and connect your Ebro account in More → Settings and account → Account."
m "3. MUY IMPORTANTE: guarda esta clave fuera de este ordenador (en tu gestor de contraseñas)." \
  "3. VERY IMPORTANT: keep this key somewhere other than this computer (in your password manager)."
m "   Sin ella no se pueden leer tu cuenta de Ebro ni los documentos que subas:" \
  "   Without it your Ebro account and the documents you upload cannot be read:"
printf '   ENCRYPTION_KEY=%s\n' "$(env_value ENCRYPTION_KEY)"
m "" ""
m "Para actualizar más adelante:  cd $DIR && bash actualizar.sh" "To update later on:  cd $DIR && bash actualizar.sh"
m "Para entrar desde fuera de casa con HTTPS y recibir avisos en el móvil: guía, apartados 7 y 8." \
  "To reach it from outside your home with HTTPS and get notifications on your phone: guide, sections 7 and 8."
m "==================================================================" "=================================================================="
