#!/bin/sh
# Starts as root only to make sure the data volume belongs to the app user, then drops privileges for good.
# A volume created by an older image (or by Docker itself) is owned by root; without this step the app could not write its tokens,
# the encryption key or the uploaded files. Everything the app does afterwards runs as `app` (no root inside the container).
set -eu
DATA_DIR="${DATA_DIR:-/app/data}"
# Temporary files (uploads spooled by the web framework, an account import of up to 500 MB) on the data volume, on disk: /tmp is a
# tmpfs that counts against the container's memory (security audit of 27-11-2026, M3/M4). Emptied on every start.
TMPDIR="$DATA_DIR/tmp"
export TMPDIR
if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA_DIR"
    chown -R app:app "$DATA_DIR"
    # As `app`, after the chown: the compose file leaves root without DAC_OVERRIDE, so root cannot write in a folder that belongs
    # to `app` (a mkdir here as root kept the container restarting)
    gosu app mkdir -p "$TMPDIR"
    gosu app find "$TMPDIR" -mindepth 1 -delete 2>/dev/null || true
    # The live Ebro sessions (SESSIONS_DIR, a tmpfs of the compose file: memory only) are written by `app`. A fresh tmpfs belongs to
    # root: chmod first, while root still owns it (it has no FOWNER), then hand it over. Without the mount the folder of the image is
    # read-only and already `app`'s: nothing to do (the app then uses /dev/shm; services/ebro_sessions.py)
    if [ -n "${SESSIONS_DIR:-}" ] && [ -d "$SESSIONS_DIR" ]; then
        chmod 700 "$SESSIONS_DIR" 2>/dev/null || true
        chown app:app "$SESSIONS_DIR" 2>/dev/null || true
    fi
    exec gosu app "$@"
fi
mkdir -p "$TMPDIR"
find "$TMPDIR" -mindepth 1 -delete 2>/dev/null || true
exec "$@"
