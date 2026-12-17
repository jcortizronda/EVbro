#!/usr/bin/env bash
# Puts a day's backup (backup.sh) back on THIS server: the database and, with --data, the data volume (encrypted documents and
# photos, push keys). Operations audit C2: the same steps as the manual restore, which were tested by hand on 27-11-2026, written
# once so nobody has to remember the order under pressure. Works in deploy/ of a source checkout and in the folder of an install
# from the public image (~/evbro, next to docker-compose.yml and .env), like backup.sh: the copies are in backups/ beside deploy/ or
# in ~/evbro/backups.
#   ./restore.sh 2026-11-28                 shows what it would do, and stops
#   ./restore.sh 2026-11-28 --yes           the database
#   ./restore.sh 2026-11-28 --data --yes    the database and the data volume
# Everything written after that backup is lost. Before touching anything it keeps a dump of the current database
# (backups/pre-restore-<time>.sql.gz). The encryption key of .env must be the backup's (env-<date>): with another one the
# Ebro passwords, documents and photos cannot be read, so it stops if they differ (copy env-<date> to .env first).
# If any step fails or the run is interrupted once the app is stopped, it says which step, that the app is stopped, where the safety
# dump is and the exact commands to load it back (review of 01-12-2026, M3: it used to stop silently with the database dropped).
set -Eeuo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
if [ -f "$HERE/../backend/Dockerfile" ]; then ROOT="$(cd "$HERE/.." && pwd)"; ENV_NAME="deploy/.env"; else ROOT="$HERE"; ENV_NAME=".env"; fi
DEST="${BACKUP_DIR:-$ROOT/backups}"
DATA_VOLUME="${DATA_VOLUME:-evbro_evbro_data}"
# <AAAA-MM-DD>, or <AAAA-MM-DD-HHMMSS> for a second backup of the same day (backup.sh names it so)
STAMP="${1:?usage: restore.sh <AAAA-MM-DD[-HHMMSS]> [--data] [--yes]}"
shift
WITH_DATA=0; YES=0
for arg in "$@"; do
    case "$arg" in
        --data) WITH_DATA=1 ;;
        --yes) YES=1 ;;
        *) echo "unknown option: $arg"; exit 2 ;;
    esac
done
cd "$HERE"
[ -f docker-compose.yml ] || { echo "no docker-compose.yml in $HERE: run restore.sh from the folder where EVbro is installed"; exit 2; }
env_value() {    # one value of an env file (Compose syntax, not shell: see backup.sh)
    local file="${2:-.env}"
    [ -f "$file" ] || return 0
    sed -n "s/^[[:space:]]*$1=//p" "$file" | tail -n 1 | sed -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
DB_USER="$(env_value POSTGRES_USER)"; DB_USER="${DB_USER:-evbro}"
DB_NAME="$(env_value POSTGRES_DB)"; DB_NAME="${DB_NAME:-evbro}"

DUMP="$DEST/evbro-db-$STAMP.sql.gz"
ARCHIVE="$DEST/evbro-data-$STAMP.tgz"
SAVED_ENV="$DEST/env-$STAMP"
fail() { echo "$(date -Is) ERROR: $*" >&2; exit 1; }

# 1. Checks that change nothing
[ -f "$DUMP" ] || fail "no database backup for $STAMP ($DUMP)"
zcat "$DUMP" | tail -n 5 | grep -c "PostgreSQL database dump complete" > /dev/null || fail "the dump is incomplete: $DUMP"
if [ "$WITH_DATA" = 1 ]; then
    [ -f "$ARCHIVE" ] || fail "no data archive for $STAMP ($ARCHIVE); without --data only the database is restored"
    tar tzf "$ARCHIVE" > /dev/null || fail "the data archive cannot be read: $ARCHIVE"
fi
if [ -f "$SAVED_ENV" ] && [ "$(env_value ENCRYPTION_KEY "$SAVED_ENV")" != "$(env_value ENCRYPTION_KEY)" ]; then
    fail "$ENV_NAME has another ENCRYPTION_KEY than the backup's ($SAVED_ENV): copy that file to $ENV_NAME first"
fi

echo "Restore of $STAMP on this server:"
echo "  database: $DUMP ($(du -h "$DUMP" | cut -f1))"
[ "$WITH_DATA" = 1 ] && echo "  data volume $DATA_VOLUME: $ARCHIVE ($(du -h "$ARCHIVE" | cut -f1))"
echo "  everything written after that backup is lost; the current database is kept first in $DEST/pre-restore-*.sql.gz"
[ "$YES" = 1 ] || { echo "Nothing done. Add --yes to go ahead."; exit 0; }

# From here on a failure (or Ctrl+C) leaves the app stopped: say where things are and how to go back
STEP=""; DB_TOUCHED=0
SAFETY="$DEST/pre-restore-$(date +%Y%m%d-%H%M%S).sql.gz"
load_safety() {
    echo "  To put back the database as it was before this restore, from $(pwd):"
    echo "    docker compose exec -T db dropdb --if-exists -U $DB_USER $DB_NAME && docker compose exec -T db createdb -U $DB_USER $DB_NAME"
    echo "    gunzip -c $SAFETY | docker compose exec -T db psql -q -U $DB_USER -v ON_ERROR_STOP=1 $DB_NAME > /dev/null"
    echo "    docker compose up -d app"
}
stopped() {    # stopped <line> [why]
    trap - ERR INT TERM
    {
        echo "$(date -Is) ERROR: the restore of $STAMP stopped at the step «$STEP» (line $1)${2:+, $2}. The app is STOPPED."
        if [ "$DB_TOUCHED" = 0 ]; then
            [ -f "$SAFETY" ] && echo "  The database was not touched (a safety dump of it is in $SAFETY)." \
                || echo "  The database was not touched; there is no safety dump (it is that step that failed)."
            echo "  Start the app again with:  docker compose up -d app   (from $(pwd))"
        elif [ "$DB_TOUCHED" = 1 ]; then
            echo "  The database may be empty or half loaded."
            load_safety
        else
            echo "  The database is the backup's already; the data volume may be half unpacked. Unpack it again and start the app:"
            echo "    docker run --rm -i -v $DATA_VOLUME:/d alpine:3.20 sh -c 'find /d -mindepth 1 -delete && tar xzf - -C /d' < $ARCHIVE"
            echo "    docker compose up -d app"
            echo "  Or go back to the database of before this restore instead:"
            load_safety
        fi
    } >&2
    rm -f "$SAFETY.part"
    exit 1
}
trap 'stopped $LINENO' ERR
trap 'stopped $LINENO interrupted' INT TERM

# 2. The app stops; the database keeps running
umask 077
STEP="stop the app"
docker compose stop app
STEP="safety dump of the current database"
docker compose exec -T db pg_dump --no-owner --no-privileges -U "$DB_USER" "$DB_NAME" | gzip > "$SAFETY.part"
zcat "$SAFETY.part" | tail -n 5 | grep -c "PostgreSQL database dump complete" > /dev/null
mv "$SAFETY.part" "$SAFETY"

# 3. The database: empty, then the dump, stopping at the first error (the procedure tested on 27-11-2026)
STEP="empty the database (dropdb, createdb)"; DB_TOUCHED=1
docker compose exec -T db dropdb -U "$DB_USER" "$DB_NAME"
docker compose exec -T db createdb -U "$DB_USER" "$DB_NAME"
STEP="load $(basename "$DUMP")"
zcat "$DUMP" | docker compose exec -T db psql -q -U "$DB_USER" -v ON_ERROR_STOP=1 "$DB_NAME" > /dev/null

# 4. The data volume, emptied and unpacked (only with --data)
if [ "$WITH_DATA" = 1 ]; then
    STEP="unpack $(basename "$ARCHIVE") into the data volume"; DB_TOUCHED=2
    # Streamed in rather than read through a mount of backups/ (the Docker daemon need not see this folder under the same path)
    docker run --rm -i -v "$DATA_VOLUME":/d alpine:3.20 sh -c 'find /d -mindepth 1 -delete && tar xzf - -C /d' < "$ARCHIVE"
fi
trap - ERR INT TERM

# 5. The app again, and its readiness, asked from inside its container (whatever BIND_ADDRESS and WEB_PORT say). «readings» alone
# failing is the Ebro cloud giving no data (a restored copy has old readings until the next one arrives), not the restore
readings_only() {
    printf '%s' "$1" | grep -Eq '"readings": ?false' && printf '%s' "$1" | grep -Eq '"database": ?true' \
        && [ "$(printf '%s' "$1" | grep -Eo ': ?false' | wc -l)" -eq 1 ]
}
docker compose up -d app
WHAT="$([ "$WITH_DATA" = 1 ] && echo "database and data volume" || echo "database")"
stale=0; body=""
for _ in $(seq 1 "${WAIT_TRIES:-60}"); do
    if docker compose exec -T app curl -fs -o /dev/null http://localhost:8080/health/ready >/dev/null 2>&1; then
        echo "$(date -Is) restored $STAMP ($WHAT); safety dump $(basename "$SAFETY")" | tee -a "$DEST/deploy.log"
        exit 0
    fi
    body="$(docker compose exec -T app curl -s http://localhost:8080/health/ready 2>/dev/null || true)"
    if readings_only "$body"; then stale=$((stale + 1)); else stale=0; fi
    if [ "$stale" -ge "${READINGS_TRIES:-20}" ]; then
        echo "$(date -Is) restored $STAMP ($WHAT); safety dump $(basename "$SAFETY"). The app works; the Ebro cloud gives no readings right now" \
            | tee -a "$DEST/deploy.log"
        exit 0
    fi
    sleep 3
done
fail "restored, but the app is not ready after 3 min: ${body:-no answer}. The previous database is in $SAFETY"
