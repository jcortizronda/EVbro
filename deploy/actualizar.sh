#!/usr/bin/env bash
# Updates an EVbro installed from the public image, in one command (release audit of 27-11-2026, A2 and §5). It lives next to the two
# files of the installation guide (docker-compose.yml and .env, docs/instalacion.md) and needs no copy of the source code:
#   cd ~/evbro && bash actualizar.sh
# 1. a dump of the database, checked, in backups/pre-actualizar-<date>.sql.gz (an update cannot be undone without it: migrations
#    only go forward); the latest KEEP_UPDATE_DUMPS of them (5) are kept, the newest always
# 2. notes the version that runs now, which is the way back
# 3. docker compose pull + up -d
# 4. waits for the app to answer /health/ready (asked from inside its container: works whatever BIND_ADDRESS and WEB_PORT say);
#    a 503 only because no car has a recent reading is the Ebro cloud, not the update: a good update with a note
# 5. says in plain Spanish what happened and how to go back, and whether docker-compose.yml is an old one worth replacing
# 6. says when GitHub has a newer copy of this very script: the update brings a new image, never a new actualizar.sh. It only says so
#    (with the command); replacing itself would leave nobody able to update the day a download came out wrong
# Messages are in Spanish: the person running it followed the Spanish or English guide and is not expected to know Docker.
set -euo pipefail
cd "$(dirname "$0")"
SELF="$(pwd)/$(basename "$0")"
# EVBRO_RAW_BASE (in the environment) lets a test compare against a local copy; nobody else needs it
RAW="${EVBRO_RAW_BASE:-https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy}"
WAIT_SECONDS="${WAIT_SECONDS:-180}"
READINGS_GRACE="${READINGS_GRACE:-60}"     # seconds of «only readings fail» after which the update is taken as good
KEEP_UPDATE_DUMPS="${KEEP_UPDATE_DUMPS:-5}"
[[ "$KEEP_UPDATE_DUMPS" =~ ^[0-9]+$ ]] && [ "$KEEP_UPDATE_DUMPS" -ge 1 ] || KEEP_UPDATE_DUMPS=1   # the dump just taken is never deleted
if [ "$WAIT_SECONDS" -ge 60 ]; then WAIT_TEXT="$((WAIT_SECONDS / 60)) min"; else WAIT_TEXT="$WAIT_SECONDS s"; fi

say() { printf '%s\n' "$*"; }
stop() { printf '\nNO SE HA ACTUALIZADO: %s\n' "$*" >&2; exit 1; }

[ -f docker-compose.yml ] || stop "no encuentro docker-compose.yml en $(pwd). Ejecuta este guion en la carpeta donde instalaste EVbro (normalmente ~/evbro)."
# A folder that builds the image from the source (a git checkout with a docker-compose.override.yml) would end up running the public
# image instead of its own build: that is not what this script is for
if [ -f docker-compose.override.yml ] && [ "${FORCE_PUBLIC_IMAGE:-0}" != "1" ]; then
    stop "esta carpeta construye EVbro desde el código (hay un docker-compose.override.yml). Ahí se actualiza con 'docker compose up -d --build'."
fi
command -v docker >/dev/null 2>&1 || stop "no encuentro la orden docker en este ordenador."
docker compose version >/dev/null 2>&1 || stop "'docker compose' no funciona (¿Docker sin el complemento Compose, o sin permiso? Prueba con sudo)."

env_value() {    # one value of .env, which is Compose syntax, not shell (as deploy/backup.sh reads it)
    [ -f .env ] || return 0
    sed -n "s/^[[:space:]]*$1=//p" .env | tail -n 1 | sed -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
DB_USER="$(env_value POSTGRES_USER)"; DB_USER="${DB_USER:-evbro}"
DB_NAME="$(env_value POSTGRES_DB)"; DB_NAME="${DB_NAME:-evbro}"

# What runs now: its version and commit are in the container's environment (backend/Dockerfile), and its image id tells later
# whether the pull brought anything new
running_env() {    # running_env <container id> <VARIABLE>
    docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2>/dev/null | sed -n "s/^$2=//p" | head -n 1
}
# The image carries its version as its git tag writes it (v2026.12.1); the guide, CHANGELOG.md, EVBRO_TAG and Ajustes → Sistema
# write 2026.12.1, and a «v» copied from here into EVBRO_TAG ends in «manifest unknown». A release is shown without it.
plain_version() {
    if [[ "$1" =~ ^v[0-9]{4}\.[0-9]{1,2}\.[0-9]+$ ]]; then printf '%s' "${1#v}"; else printf '%s' "$1"; fi
}
APP_ID="$(docker compose ps -a -q app 2>/dev/null || true)"   # -a: also a stopped one, whose image is still the way back
DB_RUNNING="$(docker compose ps -q --status running db 2>/dev/null || true)"
[ -n "$DB_RUNNING" ] || stop "la base de datos no está en marcha, así que no puedo hacer la copia de antes. Arráncala con 'docker compose up -d' y vuelve a ejecutar este guion."
OLD_IMAGE=""; OLD_VERSION=""; OLD_COMMIT=""
if [ -n "$APP_ID" ]; then
    OLD_IMAGE="$(docker inspect -f '{{.Image}}' "$APP_ID" 2>/dev/null || true)"
    OLD_VERSION="$(plain_version "$(running_env "$APP_ID" EVBRO_VERSION)")"
    OLD_COMMIT="$(running_env "$APP_ID" EVBRO_COMMIT)"
fi
# The tag to go back to: the version when it is a release (2026.12.1), otherwise the sha-<7> tag every published image also has
if [[ "$OLD_VERSION" =~ ^v?[0-9]{4}\.[0-9]{1,2}\.[0-9]+$ ]]; then
    BACK_TAG="${OLD_VERSION#v}"
elif [ -n "$OLD_COMMIT" ]; then
    BACK_TAG="sha-${OLD_COMMIT:0:7}"
else
    BACK_TAG=""
fi
say "Versión en marcha: ${OLD_VERSION:-desconocida}${OLD_COMMIT:+ (commit ${OLD_COMMIT:0:7})}"
# A version pinned in .env (EVBRO_TAG, as the way back below tells) is all `pull` can bring: when it is the one running, there is
# nothing to update, and saying «ya tenías la última versión» was wrong (item 43 rehearsal, 29-11-2026). Pinning ANOTHER version and
# running this to move to it still works.
PINNED="$(env_value EVBRO_TAG)"
if [ -n "$PINNED" ] && [ "$PINNED" != latest ] && { [ "$PINNED" = "$BACK_TAG" ] || [ "$PINNED" = "${OLD_VERSION#v}" ]; }; then
    stop "en .env está fijada la versión que ya tienes (EVBRO_TAG=$PINNED, quizá de una vuelta atrás). Para pasar a la última, borra esa línea de .env (o pon EVBRO_TAG=latest) y vuelve a ejecutar este guion."
fi

back_steps() {    # how to go back: the image that ran before and the dump taken before the update
    say "Para volver a la versión de antes:"
    if [ -n "$BACK_TAG" ]; then
        say "  1. En .env, pon la línea  EVBRO_TAG=$BACK_TAG  (o cámbiala si ya la tienes)."
    else
        say "  1. En .env, pon EVBRO_TAG= con la versión que tenías (no la he podido averiguar; la ves en CHANGELOG.md)."
    fi
    say "  2. Carga la copia de antes, porque la versión nueva puede haber cambiado la base de datos:"
    say "       docker compose stop app"
    say "       docker compose exec -T db dropdb -U $DB_USER $DB_NAME && docker compose exec -T db createdb -U $DB_USER $DB_NAME"
    # > /dev/null: psql prints a line for every sequence it sets (some two hundred); an error still shows, on stderr
    say "       gunzip -c $DUMP | docker compose exec -T db psql -q -U $DB_USER -v ON_ERROR_STOP=1 $DB_NAME > /dev/null"
    say "  3. docker compose up -d"
}

# 1. the dump, written under a temporary name and checked before it gets its real one (as deploy/backup.sh does)
umask 077
mkdir -p backups
DUMP="backups/pre-actualizar-$(date +%Y%m%d-%H%M%S).sql.gz"
say "1/4 Copiando la base de datos en $DUMP…"
if ! docker compose exec -T db pg_dump --no-owner --no-privileges -U "$DB_USER" "$DB_NAME" | gzip > "$DUMP.part"; then
    rm -f "$DUMP.part"; stop "la copia de la base de datos ha fallado (mira el mensaje de arriba). No se ha cambiado nada."
fi
if ! gzip -t "$DUMP.part" 2>/dev/null || ! zcat "$DUMP.part" | tail -n 5 | grep -q "PostgreSQL database dump complete"; then
    rm -f "$DUMP.part"; stop "la copia de la base de datos ha salido incompleta. No se ha cambiado nada."
fi
mv "$DUMP.part" "$DUMP"
# Every run leaves one (also when there was nothing new): only the latest few are kept. By name, which carries the date and time
# shellcheck disable=SC2012
OLD_DUMPS="$(ls -1 backups/pre-actualizar-*.sql.gz 2>/dev/null | grep -vxF "$DUMP" | sort -r | tail -n +"$KEEP_UPDATE_DUMPS" || true)"
if [ -n "$OLD_DUMPS" ]; then
    printf '%s\n' "$OLD_DUMPS" | xargs rm -f
    say "    Guardo las $KEEP_UPDATE_DUMPS copias más recientes de antes de actualizar; he borrado $(printf '%s\n' "$OLD_DUMPS" | wc -l | tr -d ' ') más antiguas."
fi

# 2-3. download and restart
say "2/4 Descargando la versión nueva…"
docker compose pull || stop "no se ha podido descargar la imagen (¿sin internet, o EVBRO_TAG en .env con una versión que no existe?). Sigue en marcha la versión de antes; la copia $DUMP se queda por si acaso."
say "3/4 Arrancando…"
if ! docker compose up -d; then
    printf '\n%s\n' "'docker compose up -d' ha fallado (mira el mensaje de arriba). Copia de la base de datos de antes: $(pwd)/$DUMP" >&2
    back_steps; exit 1
fi

NEW_ID="$(docker compose ps -q app 2>/dev/null || true)"
NEW_IMAGE=""
[ -n "$NEW_ID" ] && NEW_IMAGE="$(docker inspect -f '{{.Image}}' "$NEW_ID" 2>/dev/null || true)"

# 4. wait until the app answers that it is ready (database reachable, migrations done)
say "4/4 Esperando a que EVbro responda (hasta $WAIT_TEXT)…"
# /health/ready says which check failed. «readings» alone (database and polling fine) means no car has a recent reading: the Ebro
# cloud is down or gives nothing, which an update can neither cause nor fix. Telling the person to go back (dropdb and the old dump)
# for that lost what they wrote since and left them on the old version (review of 01-12-2026, M1).
readings_only() {
    printf '%s' "$1" | grep -Eq '"readings": ?false' && printf '%s' "$1" | grep -Eq '"database": ?true' \
        && [ "$(printf '%s' "$1" | grep -Eo ': ?false' | wc -l)" -eq 1 ]
}
[ "$READINGS_GRACE" -le "$WAIT_SECONDS" ] || READINGS_GRACE="$WAIT_SECONDS"
ready=0; stale=0; body=""
for _ in $(seq 1 $((WAIT_SECONDS / 3))); do
    if docker compose exec -T app curl -fs -o /dev/null http://localhost:8080/health/ready >/dev/null 2>&1; then ready=1; break; fi
    body="$(docker compose exec -T app curl -s http://localhost:8080/health/ready 2>/dev/null || true)"
    if readings_only "$body"; then
        stale=$((stale + 3))
        if [ "$stale" -ge "$READINGS_GRACE" ]; then ready=2; break; fi
    else
        stale=0
    fi
    sleep 3
done
NO_READINGS=0
[ "$ready" = 2 ] && { ready=1; NO_READINGS=1; }

if [ "$ready" != 1 ]; then
    say ""
    say "EVbro NO responde tras $WAIT_TEXT con la versión nueva${body:+ (/health/ready: $body)}."
    say "Mira el motivo con:  docker compose logs --tail 50 app"
    say "Copia de la base de datos de antes de actualizar: $(pwd)/$DUMP"
    back_steps
    exit 1
fi

NEW_VERSION="$(plain_version "$(running_env "$NEW_ID" EVBRO_VERSION)")"
say ""
readings_note() {
    [ "$NO_READINGS" = 1 ] || return 0
    say "Nota: ahora mismo la nube de Ebro no está dando lecturas de los coches. No es por la actualización: EVbro funciona y los"
    say "datos se pondrán al día solos cuando la nube vuelva."
}
# A docker-compose.yml from 0.1.0 (or any before 30-11-2026) has no tmpfs for the live Ebro sessions, nor the options added since
# (NOMINATIM_CONTACT, UPDATE_CHECK…). The new image runs on it (upgrade rehearsed on 01-12-2026: the sessions go to /dev/shm, memory
# as well, and the app's log says so), so this is a note, not a stop; the guide says to replace the file (docs/instalacion.md, 11).
# One from before 19-12-2026 has «{z}» inside a «${MAP_TILE_URL:-…}» default, which an older Docker Compose (Synology's Container
# Manager) cuts at the first «}»: the map turns grey there. The same note covers it.
compose_note() {
    if grep -q '/run/evbro/sessions' docker-compose.yml; then
        grep -q 'MAP_TILE_URL:-https' docker-compose.yml || return 0
        say ""
        say "Nota: tu docker-compose.yml es de una versión anterior. Con algunas versiones de Docker (como la de Synology) el mapa"
        say "se queda en gris por cómo escribe la dirección de los mapas. Conviene cambiarlo por el nuevo; tu .env no se toca:"
    else
        say ""
        say "Nota: tu docker-compose.yml es de una versión anterior: le faltan la carpeta en memoria para la sesión de la cuenta de Ebro"
        say "y opciones nuevas (como NOMINATIM_CONTACT). EVbro funciona con él, pero conviene cambiarlo por el nuevo; tu .env no se toca:"
    fi
    say "  cp docker-compose.yml docker-compose.yml.anterior"
    say "  curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/docker-compose.yml"
    say "  docker compose up -d"
}
# This file is downloaded once and the update never replaces it: say when the published one differs. Only a note, and silent when
# GitHub cannot be reached or UPDATE_CHECK says not to ask it (the same switch as the app's «new version» notice)
script_note() {
    case "$(env_value UPDATE_CHECK | tr '[:upper:]' '[:lower:]')" in false|0|no|off) return 0 ;; esac
    command -v curl >/dev/null 2>&1 || return 0
    local latest
    latest="$(mktemp)" || return 0
    if curl -fsS --max-time 15 -o "$latest" "$RAW/actualizar.sh" 2>/dev/null && head -n 1 "$latest" | grep -q '^#!' \
        && ! cmp -s "$latest" "$SELF"; then
        say ""
        say "Nota: hay una versión nueva de este guion (actualizar.sh). Para que la próxima vez se use la nueva, descárgala:"
        say "  cd $(pwd)"
        say "  curl -fsSLO $RAW/actualizar.sh"
    fi
    rm -f "$latest"
}
# The copy is kept even then: the pull may have brought a newer PostgreSQL 16 image, which `up -d` started
if [ -n "$OLD_IMAGE" ] && [ "$OLD_IMAGE" = "$NEW_IMAGE" ]; then
    say "Ya tenías la última versión de EVbro (${NEW_VERSION:-sin número}) y sigue funcionando."
    readings_note
    compose_note
    script_note
    say "La copia de la base de datos que he hecho antes se queda en $(pwd)/$DUMP (bórrala cuando quieras)."
    exit 0
fi
say "EVbro actualizado: ${OLD_VERSION:-desconocida} → ${NEW_VERSION:-sin número}. Funciona."
readings_note
compose_note
script_note
say "Qué cambia: CHANGELOG.md del repositorio (https://github.com/jcortizronda/EVbro/blob/main/CHANGELOG.md)."
say "Copia de la base de datos de antes de actualizar: $(pwd)/$DUMP"
back_steps
