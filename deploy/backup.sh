#!/usr/bin/env bash
# Copia de seguridad diaria de la base (la ejecuta cron en la VM). Guarda 14 días.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=/opt/inventawisp/backups
mkdir -p "$DIR"
P=$(grep '^MARIADB_ROOT_PASSWORD=' .env | cut -d= -f2)
F="$DIR/Backup_inventawisp_$(date +%d_%m_%Y_%H%M).sql.gz"
docker exec inventawisp-db mariadb-dump -uroot -p"$P" --single-transaction --quick Mikrowisp6 | gzip > "$F"
find "$DIR" -name 'Backup_inventawisp_*.sql.gz' -mtime +14 -delete
echo "$F"
