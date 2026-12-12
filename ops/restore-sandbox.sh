#!/bin/sh
set -eu
umask 077

archive=${1:?Usage: ops/restore-sandbox.sh /path/to/backup.tar verification_database /path/to/new-media-directory}
database=${2:?Set a sandbox database name starting with verify_}
media_dir=${3:?Set an empty media directory}
case "$database" in
  verify_*) ;;
  *) printf '%s\n' "Database name must start with verify_" >&2; exit 2 ;;
esac
case "$database" in
  *[!A-Za-z0-9_]*) exit 2 ;;
esac
mkdir -p "$media_dir"
if [ -n "$(ls -A "$media_dir")" ]; then
    printf '%s\n' "Media directory must be empty" >&2
    exit 2
fi
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT HUP INT TERM
tar -xf "$archive" -C "$staging" database.dump media.tar.gz
gzip -t "$staging/media.tar.gz"
docker compose exec -T db createdb -U silver "$database"
docker compose exec -T db pg_restore --exit-on-error --no-owner -U silver -d "$database" < "$staging/database.dump"
tar -xzf "$staging/media.tar.gz" -C "$media_dir"
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U silver -d "$database" \
    -c 'SELECT count(*) AS orders FROM shop_order; SELECT count(*) AS images FROM shop_productimage;'
