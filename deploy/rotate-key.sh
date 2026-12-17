#!/usr/bin/env bash
# Changes the server's encryption key (ENCRYPTION_KEY) in one go: every encrypted column of the database and every encrypted file of
# the data volume is re-encrypted with a new key, and the new key goes into .env. Usage: ./rotate-key.sh --help.
#   ./rotate-key.sh          dry run, with the app running: what would be re-encrypted and whether the key in use opens it all
#   ./rotate-key.sh --yes    the rotation: keeps the new key in .rotate-key.pending (save it off the server THEN); stops the app; copies
#                            the database, the data volume and .env and checks the copies; re-encrypts (app/db/key_rotation.py, in a
#                            one-off container of the app's image); writes the new key to .env; starts the app, checks that everything
#                            decrypts with the new key and retires a data/secret.key that still holds the old one
#   --skip-unreadable / --ignore-connections are handed to key_rotation.py (read its header before using them)
# The new key is NEW_ENCRYPTION_KEY if set, otherwise a new one (openssl rand -base64 32). It is never printed nor passed on a command
# line. Until the run ends it is kept in .rotate-key.pending (mode 600; first line the key, then the stamp of the first run's backup):
# a run that stopped anywhere is finished by running the same command again, which takes the key from there, and its way back is
# always the copy of the FIRST run. Never delete that file by hand while a rotation is unfinished: it is the only copy of the new key.
# (A run that finds nothing encrypted with the new key any more, because you went back to that copy, starts over with a fresh one.)
# Works in the deploy/ folder of a source checkout (copies in ../backups, like backup.sh) and in the folder of an install from the
# public image (docker-compose.yml and .env, copies in ./backups, like actualizar.sh). Messages in Spanish, like actualizar.sh.
set -euo pipefail
cd "$(dirname "$0")"
SELF="$(pwd)/$(basename "$0")"
WAIT_SECONDS="${WAIT_SECONDS:-180}"
DATA_VOLUME="${DATA_VOLUME:-evbro_evbro_data}"
PENDING=".rotate-key.pending"
# A source checkout has the backend next to this deploy/ folder (the presence of backup.sh said so before, but a public install may
# have downloaded backup.sh too)
if [ -f ../backend/Dockerfile ]; then DEST="${BACKUP_DIR:-$(cd .. && pwd)/backups}"; else DEST="${BACKUP_DIR:-$(pwd)/backups}"; fi

say() { printf '%s\n' "$*"; }
stop() { printf '\nNO SE HA CAMBIADO LA CLAVE: %s\n' "$*" >&2; exit 1; }

YES=0; PASS=(); SKIP_UNREADABLE=0
for arg in "$@"; do
    case "$arg" in
        --yes) YES=1 ;;
        --skip-unreadable) PASS+=("$arg"); SKIP_UNREADABLE=1 ;;
        --ignore-connections) PASS+=("$arg") ;;
        -h|--help) sed -n '2,16p' "$SELF"; exit 0 ;;
        *) stop "opción desconocida: $arg (las que hay: --yes, --skip-unreadable, --ignore-connections)" ;;
    esac
done

[ -f docker-compose.yml ] || stop "no encuentro docker-compose.yml en $(pwd)."
command -v docker >/dev/null 2>&1 || stop "no encuentro la orden docker."
docker compose version >/dev/null 2>&1 || stop "'docker compose' no funciona (¿sin permiso? Prueba con sudo)."
env_value() {    # one value of an env file (Compose syntax, not shell: as backup.sh reads it)
    local file="${2:-.env}"
    [ -f "$file" ] || return 0
    sed -n "s/^[[:space:]]*$1=//p" "$file" | tail -n 1 | sed -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
DB_USER="$(env_value POSTGRES_USER)"; DB_USER="${DB_USER:-evbro}"
DB_NAME="$(env_value POSTGRES_DB)"; DB_NAME="${DB_NAME:-evbro}"
[ -n "$(docker compose ps -q --status running db 2>/dev/null || true)" ] \
    || stop "la base de datos no está en marcha. Arráncala con 'docker compose up -d db' y vuelve a ejecutar esto."

# The new key. A run that stopped half-way left it in $PENDING, and only that one can finish the job. The file also says which
# backup the first run took (`backup=`) and whether a run got as far as re-encrypting (`started`): from then on the data may be
# half with each key, so no later copy is a way back, and the key may not be forgotten.
umask 077
# A key given by hand is read as key_rotation.py reads it: without the blanks around it. Pasted with a space, the tool encrypted
# with the trimmed key while this script compared and wrote the untrimmed one: the run after .env got it stopped the app, the tool
# refused «the same key» and nothing could go on. And only what a line of .env holds without quotes (the tool refuses the rest).
GIVEN_KEY="${NEW_ENCRYPTION_KEY:-}"
GIVEN_KEY="${GIVEN_KEY#"${GIVEN_KEY%%[![:space:]]*}"}"; GIVEN_KEY="${GIVEN_KEY%"${GIVEN_KEY##*[![:space:]]}"}"
if [ -n "$GIVEN_KEY" ] && ! ( LC_ALL=C; [[ "$GIVEN_KEY" =~ ^[A-Za-z0-9+/=_.-]+$ ]] ); then
    stop "la clave nueva (NEW_ENCRYPTION_KEY) solo puede llevar letras, números y + / = _ . - (es lo que da: openssl rand -base64 32)."
fi
RESUMED=0; FIRST_STAMP=""; STARTED=0; GENERATED=0
if [ -f "$PENDING" ]; then
    NEW_KEY="$(sed -n '1p' "$PENDING" | tr -d '\r\n')"
    [ -n "$NEW_KEY" ] || stop "$PENDING está vacío. No lo borres a mano: mira ./rotate-key.sh --help."
    if [ -n "$GIVEN_KEY" ] && [ "$GIVEN_KEY" != "$NEW_KEY" ]; then
        stop "hay una rotación sin terminar con otra clave ($PENDING). Termínala sin NEW_ENCRYPTION_KEY (vuelve a ejecutar con --yes)."
    fi
    FIRST_STAMP="$(sed -n 's/^backup=//p' "$PENDING" | tail -n 1 | tr -d '\r')"
    if grep -qx 'started' "$PENDING" || [ -z "$FIRST_STAMP" ]; then STARTED=1; fi     # no `backup=`: an older version of this script
    RESUMED=1
    say "Hay una rotación sin terminar: sigo con la clave nueva guardada en $PENDING."
elif [ -n "$GIVEN_KEY" ]; then
    NEW_KEY="$GIVEN_KEY"
elif command -v openssl >/dev/null 2>&1; then
    NEW_KEY="$(openssl rand -base64 32)"; GENERATED=1
else
    NEW_KEY="$(head -c 32 /dev/urandom | base64 | tr -d '\n')"; GENERATED=1
fi
CURRENT_KEY="$(env_value ENCRYPTION_KEY)"
IN_ENV=0
[ "$RESUMED" = 1 ] && [ "$CURRENT_KEY" = "$NEW_KEY" ] && IN_ENV=1      # the re-encryption ended and .env was written: only the check is left
if [ "$RESUMED" = 0 ] && [ -n "$CURRENT_KEY" ] && [ "$CURRENT_KEY" = "$NEW_KEY" ]; then
    stop "la clave nueva (NEW_ENCRYPTION_KEY) es la que ya está en .env."
fi

rotation() {    # key_rotation.py in a one-off container of the app's image: same volumes and .env, the new key only in its environment.
    # Straight into python as `app`: the image's entrypoint empties the data volume's tmp/, which the running app may be using
    NEW_ENCRYPTION_KEY="$NEW_KEY" docker compose run --rm --no-deps -T --entrypoint python --user app -e NEW_ENCRYPTION_KEY \
        app -m app.db.key_rotation "$@"
}
write_pending() {    # write_pending <stamp of the first run's backup> [started]
    { printf '%s\n' "$NEW_KEY"; printf 'backup=%s\n' "$1"; [ -z "${2:-}" ] || printf 'started\n'; } > "$PENDING.part"
    mv "$PENDING.part" "$PENDING"
}

if [ "$YES" != 1 ]; then
    if [ "$IN_ENV" = 1 ]; then
        say "La clave nueva ya está en .env: solo falta arrancar la aplicación y comprobarla. Hazlo con: $0 --yes"
        exit 0
    fi
    say "Simulación (la aplicación sigue en marcha; no se cambia nada):"
    rc=0; rotation ${PASS[@]+"${PASS[@]}"} || rc=$?
    [ "$rc" = 0 ] || stop "la simulación ha encontrado problemas (arriba). Resuélvelos antes de rotar la clave."
    say ""
    say "Para hacerlo de verdad: $0 --yes   (para la aplicación unos minutos)."
    say "Antes de tocar nada, la clave nueva queda en $(pwd)/$PENDING: guárdala entonces fuera del servidor (gestor de contraseñas)."
    exit 0
fi

mkdir -p "$DEST"
[ -f .env ] || : > .env                      # an install with every default has none: the key has to live somewhere
first_files() {    # the three files of the first run's backup
    FIRST_DUMP="$DEST/pre-rotate-$FIRST_STAMP.sql.gz"
    FIRST_ARCHIVE="$DEST/pre-rotate-$FIRST_STAMP-data.tgz"
    FIRST_ENV="$DEST/pre-rotate-$FIRST_STAMP-env"
}
first_complete() { [ -n "$FIRST_STAMP" ] && [ -f "$FIRST_DUMP" ] && [ -f "$FIRST_ARCHIVE" ] && [ -f "$FIRST_ENV" ]; }
way_back() {    # way_back <1 when .env already holds the new key>: back to before the rotation, ALWAYS with the first run's copy
    first_files
    if first_complete; then
        say "Para volver a como estaba antes de la rotación (con la copia de la PRIMERA pasada, pre-rotate-$FIRST_STAMP, que lleva la clave"
        say "vieja; se pierde lo que se haya escrito después):"
        [ "$1" = 1 ] && say "    docker compose stop app"
        say "    docker compose exec -T db dropdb -U $DB_USER $DB_NAME && docker compose exec -T db createdb -U $DB_USER $DB_NAME"
        say "    gunzip -c $FIRST_DUMP | docker compose exec -T db psql -q -U $DB_USER -v ON_ERROR_STOP=1 $DB_NAME > /dev/null"
        say "    docker run --rm -i -v $DATA_VOLUME:/d alpine:3.20 sh -c 'find /d -mindepth 1 -delete && tar xzf - -C /d' < $FIRST_ARCHIVE"
        [ "$1" = 1 ] && say "    cp $FIRST_ENV $(pwd)/.env"
        say "    docker compose up -d app"
    else
        say "La copia de la primera pasada${FIRST_STAMP:+ (pre-rotate-$FIRST_STAMP)} no está entera en $DEST: desde este servidor no hay vuelta"
        say "atrás. Termina la rotación (arregla la causa y vuelve a ejecutar $0 --yes) o usa una copia de antes que tengas fuera."
    fi
    say "No borres $(pwd)/$PENDING: lleva la clave nueva (algo puede estar ya cifrado con ella) y la próxima '--yes' la vuelve a usar."
    say "Si vuelves atrás, esa '--yes' verá que ya no queda nada cifrado con la clave nueva y empezará de cero, con una copia nueva."
}

# From the moment this script stops the app until it is back up, no exit is silent: whatever cuts the run (Ctrl+C, a signal, a
# command that fails under `set -e`) ends by saying that the app is stopped and what to run. The exits that already explain it
# set EXPLAINED.
APP_STOPPED=0; EXPLAINED=0
app_left_stopped() {
    code=$?
    if [ "$APP_STOPPED" = 1 ] && [ "$EXPLAINED" = 0 ] && [ "$code" != 0 ]; then
        {
            say ""
            say "ATENCIÓN: esto se ha cortado (código $code) y la aplicación está PARADA."
            if [ -f "$PENDING" ] && { grep -qx 'started' "$PENDING" || [ "$(env_value ENCRYPTION_KEY)" = "$NEW_KEY" ]; }; then
                say "No la arranques a mano: vuelve a ejecutar  $0 --yes  y seguirá por donde iba, con la clave guardada en $(pwd)/$PENDING."
            else
                say "Todavía no se había cifrado nada. Vuelve a ejecutar  $0 --yes  o, si prefieres dejarlo, arráncala: docker compose up -d app"
            fi
        } >&2
    fi
}
trap app_left_stopped EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

finish() {    # step 5 (also all a resumed run does when .env already has the new key): start, check, retire the old key file
    say "5/5 Arrancando y comprobando…"
    APP_STOPPED=1                            # this run stopped it, or an earlier one that got as far as writing .env did
    docker compose up -d app
    APP_STOPPED=0
    ready=0
    for _ in $(seq 1 $((WAIT_SECONDS / 3))); do
        if docker compose exec -T app curl -fs -o /dev/null http://localhost:8080/health/ready >/dev/null 2>&1; then ready=1; break; fi
        sleep 3
    done
    if [ "$ready" != 1 ]; then
        say "    Aviso: /health/ready no contesta bien tras $WAIT_SECONDS s ($(docker compose exec -T app curl -s http://localhost:8080/health/ready 2>/dev/null || echo 'sin respuesta'))."
        say "    Si solo falla «readings» es la nube de Ebro, no la clave."
    fi
    if ! docker compose exec -T -u app app python -m app.db.key_rotation --verify; then
        if [ "$SKIP_UNREADABLE" = 1 ]; then
            say "    Lo que no se descifra (arriba) son los valores que ya no se abrían antes y que --skip-unreadable ha dejado como estaban."
        else
            {
                say ""
                say "La comprobación ha fallado (arriba): hay valores que no se descifran con la clave nueva. La aplicación está en marcha con"
                say "la clave nueva, que está en .env y en $(pwd)/$PENDING."
                say "- Si son los que ya no se abrían antes de rotar (los que dejó --skip-unreadable), la rotación está hecha: dala por"
                say "  terminada con  $0 --yes --skip-unreadable"
                say "- Si son otros, arregla la causa y vuelve a ejecutar  $0 --yes  (solo arranca y comprueba otra vez), o vuelve atrás."
                way_back 1
            } >&2
            exit 1
        fi
    fi
    retired="$(docker compose exec -T -u app app python -m app.db.key_rotation --retire-key-file 2>&1)" \
        || say "    Aviso: no he podido retirar data/secret.key ($retired). Si existe, lleva la clave VIEJA: quítalo del volumen a mano."
    [ -n "$retired" ] && say "    $retired"
    rm -f "$PENDING"
    say ""
    say "Clave cambiada. Ahora, sin falta:"
    say "  1. La clave nueva es la línea ENCRYPTION_KEY de $(pwd)/.env: si no la guardaste ya fuera del servidor, hazlo ahora (gestor de"
    say "     contraseñas), en lugar de la vieja."
    first_files
    say "  2. Las copias de antes (también ${FIRST_STAMP:+pre-rotate-$FIRST_STAMP en $DEST}) siguen con la clave VIEJA: guárdalas mientras"
    say "     puedas necesitar volver atrás y bórralas después, también las de fuera del servidor."
    say "  3. Comprueba en la app una cuenta de Ebro conectada, un documento o una factura y un aviso de prueba."
    exit 0
}

if [ "$IN_ENV" = 1 ]; then
    say "La clave nueva ya está en .env (una pasada anterior terminó de cifrar): solo falta arrancar y comprobar."
    finish
fi

# The key is saved before anything else, and the operator is told to take it off the server now: if the server is lost half-way, the
# copy in the password manager is the only way to read what is already encrypted with it
# A run marked `started` may have nothing encrypted with the new key after all: it failed before its first write, or the operator
# went back to the first run's copy (the way back above) and the app has been running with the old key since. That copy is then
# old: going back to it after a new failure would lose everything written in between. key_rotation.py is asked (it only reads);
# when it says «nothing», this is a first run again, with a fresh copy. Any other answer (something is encrypted, it cannot tell,
# or an image from before the question existed) keeps the first run's copy as the only way back.
if [ "$STARTED" = 1 ]; then
    urc=0; rotation --untouched >/dev/null 2>&1 || urc=$?
    if [ "$urc" = 0 ]; then
        STARTED=0
        say "Ya no queda nada cifrado con la clave nueva: esta pasada empieza de cero, con una copia de seguridad nueva."
    fi
fi
STARTED_BEFORE="$STARTED"
if [ "$STARTED" = 1 ]; then
    STAMP="$FIRST_STAMP"                     # the first run's copy stays the way back; a copy of half-rotated data is not one
else
    STAMP="$(date +%Y%m%d-%H%M%S)"           # nothing was re-encrypted yet (first run, or an earlier one cut before step 3)
    [ "$STAMP" != "$FIRST_STAMP" ] || STAMP="$STAMP-2"
    FIRST_STAMP="$STAMP"
    write_pending "$STAMP"
fi
if [ "$RESUMED" = 0 ]; then
    say "La clave nueva está guardada en $(pwd)/$PENDING (su primera línea; no sale en pantalla). Guárdala AHORA fuera del servidor,"
    say "en tu gestor de contraseñas: si el servidor se pierde a mitad de la rotación, será la única copia. Para verla:"
    say "    head -n 1 $(pwd)/$PENDING"
    if [ "$GENERATED" = 1 ] && [ -t 0 ] && [ -t 1 ]; then
        trap 'rm -f "$PENDING"; stop "cancelado: no se ha tocado nada."' INT
        read -r -p "Pulsa Intro cuando la hayas guardado (Ctrl+C para no seguir; no se habrá tocado nada)… " _
        trap 'exit 130' INT
    fi
fi
first_files
DUMP="$FIRST_DUMP"; ARCHIVE="$FIRST_ARCHIVE"; SAVED_ENV="$FIRST_ENV"
nothing_changed() {    # this run wrote nothing: the app goes back up with the key it had, and a key never used is forgotten
    rm -f "$DEST/pre-rotate-$STAMP"*.part
    EXPLAINED=1
    if [ "$STARTED_BEFORE" = 1 ]; then
        { say ""; say "$1 Esta pasada no ha cambiado nada, pero una anterior ya empezó a cifrar: la aplicación sigue parada."
          say "Arregla la causa y vuelve a ejecutar $0 --yes."; way_back 0; } >&2
        exit 1
    fi
    rm -f "$PENDING"
    if docker compose up -d app >/dev/null 2>&1; then
        stop "$1 La aplicación vuelve a estar en marcha con la clave de antes."
    fi
    stop "$1 No se ha cambiado nada, pero la aplicación NO ha vuelto a arrancar: arráncala con  docker compose up -d app"
}

say "1/5 Parando la aplicación…"
APP_STOPPED=1
docker compose stop app

if [ "$STARTED_BEFORE" = 1 ]; then
    if first_complete; then
        say "2/5 Copia de seguridad: sirve la de la primera pasada (pre-rotate-$FIRST_STAMP en $DEST), de antes de empezar a cifrar."
    else
        say "2/5 Copia de seguridad: la de la primera pasada${FIRST_STAMP:+ (pre-rotate-$FIRST_STAMP)} no está entera en $DEST; sigo para terminar."
    fi
else
    say "2/5 Copia de seguridad en $DEST (pre-rotate-$STAMP)…"
    rm -f "$DEST"/pre-rotate-*.part               # what an earlier run cut during its copy left half-written
    docker compose exec -T db pg_dump --no-owner --no-privileges -U "$DB_USER" "$DB_NAME" | gzip > "$DUMP.part" \
        || nothing_changed "la copia de la base de datos ha fallado."
    { gzip -t "$DUMP.part" && zcat "$DUMP.part" | tail -n 5 | grep -q "PostgreSQL database dump complete"; } \
        || nothing_changed "la copia de la base de datos ha salido incompleta."
    mv "$DUMP.part" "$DUMP"
    # Streamed out rather than written through a second mount: the file is ours (umask 077) and the Docker daemon does not need to
    # see this folder under the same path (it does not on a remote daemon or a development container)
    docker run --rm -v "$DATA_VOLUME":/d:ro alpine:3.20 tar czf - -C /d . > "$ARCHIVE.part" \
        || nothing_changed "la copia del volumen de datos ($DATA_VOLUME) ha fallado."
    tar tzf "$ARCHIVE.part" > /dev/null || nothing_changed "la copia del volumen de datos no se puede leer."
    mv "$ARCHIVE.part" "$ARCHIVE"
    # In braces with its own `||`: `set -e` does not stop at a command that fails before the last one of an `&&` list, so a
    # failed cp (disk full) used to go on, re-encrypt and leave the OLD key nowhere on the server once .env was rewritten
    { cp .env "$SAVED_ENV.part" && mv "$SAVED_ENV.part" "$SAVED_ENV" && [ -f "$SAVED_ENV" ]; } \
        || nothing_changed "la copia de .env ha fallado."
    if [ -n "$CURRENT_KEY" ]; then where_old=".env copiado (lleva la clave VIEJA)"
    else where_old=".env copiado (sin ENCRYPTION_KEY: la clave vieja es data/secret.key, dentro de la copia del volumen)"; fi
    say "    base de datos $(du -h "$DUMP" | cut -f1), volumen $(du -h "$ARCHIVE" | cut -f1), $where_old."
fi

say "3/5 Cifrando con la clave nueva…"
write_pending "$FIRST_STAMP" started     # from here on the data may be half with each key
rc=0; rotation --apply --backup-checked ${PASS[@]+"${PASS[@]}"} || rc=$?
if [ "$rc" = 2 ]; then
    nothing_changed "key_rotation.py se ha negado (el motivo, arriba)."
elif [ "$rc" != 0 ]; then
    EXPLAINED=1
    {
        say ""
        say "PARADO A MEDIAS (código $rc). La aplicación sigue parada y .env sigue con la clave vieja: NO la arranques."
        say "Para terminar: arregla la causa (el mensaje de arriba) y vuelve a ejecutar  $0 --yes  (toma la clave de $PENDING)."
        way_back 0
    } >&2
    exit 1
fi

say "4/5 Guardando la clave nueva en .env…"
# The first ENCRYPTION_KEY line is replaced and any other dropped (the last one would win in Compose); with none, it is added. The key
# reaches awk through its environment, never its command line (which `ps` shows to every user of the machine)
NEW_KEY="$NEW_KEY" awk '
    /^[[:space:]]*ENCRYPTION_KEY=/ { if (!done) { print "ENCRYPTION_KEY=" ENVIRON["NEW_KEY"]; done = 1 }; next }
    { print }
    END { if (!done) print "ENCRYPTION_KEY=" ENVIRON["NEW_KEY"] }' .env > .env.rotate.part
if [ "$(env_value ENCRYPTION_KEY .env.rotate.part)" != "$NEW_KEY" ]; then
    rm -f .env.rotate.part
    say "No he podido escribir .env. La clave nueva es la primera línea de $(pwd)/$PENDING: ponla a mano en la línea ENCRYPTION_KEY= de .env y vuelve a ejecutar $0 --yes (solo arrancará y comprobará)." >&2
    exit 1
fi
chmod 600 .env.rotate.part
mv .env.rotate.part .env

finish
