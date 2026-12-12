#!/bin/sh
set -eu
umask 077

backup_dir=${1:?Usage: ops/backup.sh /path/to/backup-location}
stamp=$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$backup_dir"
staging=$(mktemp -d "$backup_dir/.silver-XXXXXXXX")
trap 'rm -rf "$staging"' EXIT HUP INT TERM

docker compose exec -T db pg_dump -U silver -d silver -Fc > "$staging/database.dump"
docker compose exec -T web tar -C /data/media -cf - . > "$staging/media.tar"
gzip "$staging/media.tar"
gzip -t "$staging/media.tar.gz"
docker compose exec -T db pg_restore --list < "$staging/database.dump" > "$staging/database.list"
tar -C "$staging" -cf "$staging/bundle.tar" database.dump media.tar.gz database.list
mv "$staging/bundle.tar" "$backup_dir/silver-$stamp.tar"
printf '%s\n' "$backup_dir/silver-$stamp.tar"
