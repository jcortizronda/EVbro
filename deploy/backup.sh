#!/usr/bin/env bash
# Daily backup of EVbro: a dump of the database, an archive of the data volume (tokens, encrypted documents/invoices/photos,
# VAPID key, secret.key) and .env, which holds ENCRYPTION_KEY (without the key nothing of the above can be read).
# Keeps KEEP_DAYS days in backups/ (KEEP_PRE_DAYS for the hand-made pre-*.sql.gz dumps) and removes EVbro's own untagged images.
# Works in the two layouts, like rotate-key.sh (review of 01-12-2026, B8):
#   source checkout: deploy/backup.sh, deploy/.env, copies in backups/ beside deploy/
#       0 4 * * * /srv/evbro/deploy/backup.sh >> /srv/evbro/backups/backup.log 2>&1          (cron, as root; /srv/evbro is an example)
#   public image:    ~/evbro/backup.sh next to docker-compose.yml and .env, copies in ~/evbro/backups (docs/instalacion.md, 10)
#       0 4 * * * cd $HOME/evbro && bash backup.sh >> $HOME/evbro/backup.log 2>&1            (crontab -e of the user that runs Docker)
# A second run on the same day keeps both sets (the later one is named <date>-<HHMMSS>), so it can run more than once a day.
# backups/ stays on this machine: it protects against a bad migration, not against losing the machine. A copy OFF the server is
# up to whoever runs it (another disk, a NAS, a cloud folder); nothing here does it.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# A source checkout has the backend beside this deploy/ folder; an install from the public image is a single folder
if [ -f "$HERE/../backend/Dockerfile" ]; then ROOT="$(cd "$HERE/.." && pwd)"; ENV_NAME="deploy/.env"; else ROOT="$HERE"; ENV_NAME=".env"; fi
ENV_FILE="$HERE/.env"
DEST="${BACKUP_DIR:-$ROOT/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
KEEP_PRE_DAYS="${KEEP_PRE_DAYS:-30}"
KEEP_PRE_COUNT="${KEEP_PRE_COUNT:-10}"   # and no more than the latest 10: deploying often, 30 days of them filled the disk first (ops audit A6)
DB_CONTAINER="${DB_CONTAINER:-evbro-db}"
DATA_VOLUME="${DATA_VOLUME:-evbro_evbro_data}"
# Where the outcome is left for the server's operator (a status file, an outside watcher): ops_status.sh beside this script when
# this install has it; without it the outcome is only this script's exit code and its log.
if [ -f "$HERE/ops_status.sh" ]; then
    # shellcheck source=/dev/null
    . "$HERE/ops_status.sh"
else
    report_status() { :; }
fi
env_value() {
    # One value of .env. The file is NOT sourced: it is Compose syntax, not shell, and a line such as
    # `SMTP_FROM=EVbro <mail@example.com>` is a shell syntax error that used to stop the whole backup.
    [ -f "$ENV_FILE" ] || return 0
    sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1 | sed -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
# Without .env the backup goes on (an install with every default has none), but it says so: the copy has no ENCRYPTION_KEY
# beside it (without it nothing encrypted can be read back, unless the key is data/secret.key, which the volume's archive holds),
# and the database user and name are the defaults, which may not be this install's (operations audit A1)
NOTE=""
if [ ! -f "$ENV_FILE" ]; then
    NOTE="no $ENV_NAME: no copy of ENCRYPTION_KEY with this backup, and the default database user and name were used"
    echo "$(date -Is) WARNING: $NOTE" >&2
fi
DB_USER="${POSTGRES_USER:-$(env_value POSTGRES_USER)}"      # the install may have changed them
DB_NAME="${POSTGRES_DB:-$(env_value POSTGRES_DB)}"
DB_USER="${DB_USER:-evbro}"
DB_NAME="${DB_NAME:-evbro}"
STAMP="$(date +%F)"

umask 077
mkdir -p "$DEST"
# A second run the same day used to overwrite the first (operations audit A1): it gets the time in its name instead, and
# deploy/restore.sh takes that name as it is (restore.sh 2026-11-29-160000)
if [ -e "$DEST/evbro-db-$STAMP.sql.gz" ] || [ -e "$DEST/evbro-data-$STAMP.tgz" ] || [ -e "$DEST/env-$STAMP" ]; then
    STAMP="$STAMP-$(date +%H%M%S)"
fi
# Each file is written under a temporary name, checked, and only then given its real name: a dump cut short (the database
# stopped, the disk full) used to stay as the day's backup, looking fine (operations audit, 27-11-2026). Any failure ends the
# script with an error code (and is reported, where this install reports its runs: report_status above).
fail() { echo "$(date -Is) ERROR: $*" >&2; rm -f "$DEST"/*.part; report_status backup false "$*"; exit 1; }
trap 'fail "stopped at line $LINENO"' ERR          # any other failure (set -e) is reported too
docker exec "$DB_CONTAINER" pg_dump --no-owner --no-privileges -U "$DB_USER" "$DB_NAME" | gzip > "$DEST/evbro-db-$STAMP.sql.gz.part" || fail "pg_dump"
gzip -t "$DEST/evbro-db-$STAMP.sql.gz.part" || fail "the database dump is not a valid gzip"
zcat "$DEST/evbro-db-$STAMP.sql.gz.part" | tail -n 5 | grep -c "PostgreSQL database dump complete" > /dev/null || fail "the database dump is incomplete"
mv "$DEST/evbro-db-$STAMP.sql.gz.part" "$DEST/evbro-db-$STAMP.sql.gz"
# A dump far smaller than the previous one is complete and valid but says something went wrong with the data (a table emptied by
# mistake, the wrong database): it is kept, and the run ends with an error once the rest is done (operations audit A1)
SHRUNK=""
# `|| true`: with no earlier dump grep finds nothing and fails, and with pipefail the first backup of a new install stopped here
# shellcheck disable=SC2012
PREVIOUS="$(ls -1t "$DEST"/evbro-db-*.sql.gz 2>/dev/null | { grep -vxF "$DEST/evbro-db-$STAMP.sql.gz" || true; } | head -n 1)"
if [ -n "$PREVIOUS" ]; then
    NOW_SIZE=$(stat -c %s "$DEST/evbro-db-$STAMP.sql.gz"); BEFORE_SIZE=$(stat -c %s "$PREVIOUS")
    if [ "$BEFORE_SIZE" -gt 0 ] && [ $((NOW_SIZE * 100 / BEFORE_SIZE)) -lt 50 ]; then
        SHRUNK="the database dump is $((NOW_SIZE * 100 / BEFORE_SIZE)) % of the previous one ($(basename "$PREVIOUS")): check the data"
    fi
fi
if [ -f "$ENV_FILE" ]; then cp "$ENV_FILE" "$DEST/env-$STAMP"; fi
# Streamed out of the container rather than written through a mount of backups/: the file is ours (umask 077), also for a user that
# is not root (a file written by the container belonged to root and the chmod that followed failed), and the Docker daemon does not
# need to see this folder under the same path
docker run --rm -v "$DATA_VOLUME":/d:ro alpine:3.20 tar czf - -C /d . > "$DEST/evbro-data-$STAMP.tgz.part" || fail "archive of the data volume"
tar tzf "$DEST/evbro-data-$STAMP.tgz.part" > /dev/null || fail "the archive of the data volume is not readable"
mv "$DEST/evbro-data-$STAMP.tgz.part" "$DEST/evbro-data-$STAMP.tgz"
find "$DEST" -maxdepth 1 \( -name 'evbro-db-*.sql.gz' -o -name 'evbro-data-*.tgz' -o -name 'env-*' \) -mtime +"$KEEP_DAYS" -delete
# The dumps taken by hand before a deploy or a data fix (pre-*.sql.gz): kept longer, but not for ever, and readable only by root
find "$DEST" -maxdepth 1 -name 'pre-*.sql.gz' -mtime +"$KEEP_PRE_DAYS" -delete
# `|| true` as above: on a server without any hand-made pre-*.sql.gz dump, ls fails and the run stopped here
# shellcheck disable=SC2012
{ ls -1t "$DEST"/pre-*.sql.gz 2>/dev/null || true; } | tail -n +"$((KEEP_PRE_COUNT + 1))" | xargs -r rm -f
find "$DEST" -maxdepth 1 -type f -name '*.sql.gz' -perm /077 -exec chmod 600 {} +
# Only EVbro's own untagged images (the label of backend/Dockerfile), never the rest of the machine's: this used to prune every
# dangling image and the whole build cache of the host (operations audit A1). Tagged images stay.
docker image prune -f --filter "label=org.opencontainers.image.title=EVbro" >/dev/null 2>&1 || true
[ -n "$SHRUNK" ] && { echo "$(date -Is) ERROR: $SHRUNK" >&2; report_status backup false "$SHRUNK"; exit 3; }
SIZES="database $(du -h "$DEST/evbro-db-$STAMP.sql.gz" | cut -f1), files $(du -h "$DEST/evbro-data-$STAMP.tgz" | cut -f1)${NOTE:+; $NOTE}"
report_status backup true "$SIZES"
echo "$(date -Is) ok: $DEST/evbro-db-$STAMP.sql.gz + evbro-data-$STAMP.tgz ($SIZES)"
