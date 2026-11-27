#!/usr/bin/env bash
# Encrypted PostgreSQL backups (Phase H4; HIPAA 45 CFR 164.308(a)(7)(ii)(A) data backup plan,
# 164.312(a)(2)(iv) encryption). Runs in the postgres:17 image (pg_dump, pg_restore, gpg included).
#
#   backup.sh once                 one backup now
#   backup.sh loop                 a backup every BACKUP_INTERVAL_SECONDS (default 86400), forever
#   backup.sh restore FILE DBNAME  decrypt FILE and restore it into the existing, empty database DBNAME
#
# Connection: PGHOST, PGPORT, PGUSER, PGPASSWORD, PGDATABASE (the owner / admin login; the app role
# cannot read everything). BACKUP_PASSPHRASE encrypts with AES-256 (gpg symmetric); keep it in a
# secrets manager, never next to the backups. Backups go to BACKUP_DIR (default /backups) as
# cds-<UTC time>.dump.gpg plus a .sha256 file; files older than BACKUP_KEEP_DAYS (default 35) are
# deleted. Nothing unencrypted is written to disk. Copy BACKUP_DIR off the host (another site).
set -euo pipefail

: "${PGHOST:?set PGHOST}" "${PGUSER:?set PGUSER}" "${PGPASSWORD:?set PGPASSWORD}"
: "${BACKUP_PASSPHRASE:?set BACKUP_PASSPHRASE}"
DIR="${BACKUP_DIR:-/backups}"
KEEP="${BACKUP_KEEP_DAYS:-35}"
INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"
export GNUPGHOME="$(mktemp -d)"
GPG=(gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-fd 3)

backup_once() {
  : "${PGDATABASE:?set PGDATABASE}"
  mkdir -p "$DIR"
  local ts out tmp
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  out="$DIR/cds-$ts.dump.gpg"
  tmp="$out.partial"
  pg_dump --format=custom --compress=6 \
    | "${GPG[@]}" --symmetric --cipher-algo AES256 --output "$tmp" 3<<<"$BACKUP_PASSPHRASE"
  mv "$tmp" "$out"
  (cd "$DIR" && sha256sum "$(basename "$out")" > "$(basename "$out").sha256")
  find "$DIR" -maxdepth 1 -name 'cds-*.dump.gpg*' -mtime +"$KEEP" -delete
  echo "backup ok: $out ($(stat -c %s "$out") bytes)"
}

restore() {
  local file="$1" target="$2"
  (cd "$(dirname "$file")" && sha256sum -c "$(basename "$file").sha256")
  "${GPG[@]}" --decrypt "$file" 3<<<"$BACKUP_PASSPHRASE" \
    | pg_restore --exit-on-error --dbname="$target"
  echo "restore ok: $file -> $target"
}

case "${1:-}" in
  once) backup_once ;;
  loop)
    while true; do
      backup_once || echo "backup FAILED at $(date -u +%FT%TZ)" >&2
      sleep "$INTERVAL"
    done ;;
  restore) restore "${2:?file}" "${3:?target database}" ;;
  *) echo "usage: backup.sh once | loop | restore FILE DBNAME" >&2; exit 2 ;;
esac
