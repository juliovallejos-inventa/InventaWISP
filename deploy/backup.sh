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
# Módulo Carros: base SQLite y archivos subidos (storage/), mismo periodo de 14 días
C=/opt/inventawisp/data/carros
if [ -d "$C/storage" ]; then
  FC="$DIR/Backup_carros_$(date +%d_%m_%Y_%H%M).tar.gz"
  docker exec inventawisp-carros php -r '$p=new PDO("sqlite:/var/www/html/carros/storage/database/app.sqlite");$p->exec("PRAGMA wal_checkpoint(FULL)");' 2>/dev/null || true
  tar -czf "$FC" -C "$C" storage/database storage/uploads
  find "$DIR" -name 'Backup_carros_*.tar.gz' -mtime +14 -delete
  echo "$FC"
fi
