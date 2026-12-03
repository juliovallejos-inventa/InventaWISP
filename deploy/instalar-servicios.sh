#!/usr/bin/env bash
# Instala los servicios del servidor: respaldo diario (11:55) y actualizador (Ajustes › Actualizar sistema).
#   Uso: sudo bash deploy/instalar-servicios.sh
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Ejecuta con sudo"; exit 1; }
DIR="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p /opt/inventawisp/actualizaciones/paquetes /opt/inventawisp/versiones /opt/inventawisp/backups /opt/inventawisp/data/radius-log
chmod +x "$DIR"/deploy/*.sh
for u in inventawisp-backup.service inventawisp-backup.timer inventawisp-actualizador.service inventawisp-actualizador.path inventawisp-radius.service inventawisp-radius.path inventawisp-radius-fw.service; do
  sed "s|@DIR@|$DIR|g" "$DIR/deploy/systemd/$u" > "/etc/systemd/system/$u"
done
systemctl daemon-reload
systemctl enable --now inventawisp-backup.timer inventawisp-actualizador.path inventawisp-radius.path inventawisp-radius-fw.service
echo "Servicios instalados para $DIR"
