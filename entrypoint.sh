#!/bin/sh
# Daten dem unprivilegierten Benutzer geben (Unraid: nobody:users) und ohne root starten
set -e
PUID="${PUID:-99}"
PGID="${PGID:-100}"
DATA_DIR="${DATA_DIR:-/data}"
mkdir -p "$DATA_DIR" ${BACKUP_DIR:+"$BACKUP_DIR"}
chown -R "$PUID:$PGID" "$DATA_DIR" ${BACKUP_DIR:+"$BACKUP_DIR"}
exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
