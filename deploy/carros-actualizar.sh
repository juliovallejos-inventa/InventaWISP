#!/usr/bin/env bash
# Actualiza el módulo Carros con el ZIP oficial del sistema de carros (Control Vehicular).
#   sudo bash deploy/carros-actualizar.sh /ruta/carros.zip
# Conserva storage/ (base, archivos y respaldos), respalda antes y corre el migrador del propio sistema (update.php).
set -euo pipefail
ZIP="${1:?Indica el ZIP}"
C=/opt/inventawisp/data/carros
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
unzip -q "$ZIP" -d "$T"
SRC="$T"; [ -f "$SRC/index.php" ] || SRC=$(dirname "$(find "$T" -maxdepth 3 -name index.php -path '*/index.php' | head -1)")
[ -f "$SRC/index.php" ] && [ -f "$SRC/config.php" ] || { echo "El ZIP no parece el sistema de carros"; exit 1; }
echo "Versión nueva: $(cat "$SRC/VERSION" 2>/dev/null || echo '?')  ·  actual: $(cat "$C/VERSION" 2>/dev/null || echo '?')"
B=/opt/inventawisp/backups/carros_antes_de_actualizar_$(date +%Y%m%d_%H%M).tar.gz
tar -czf "$B" -C "$C" .
echo "Respaldo completo: $B"
rsync -a --exclude 'storage/database/' --exclude 'storage/uploads/' --exclude 'storage/backups/' "$SRC"/ "$C"/
chown -R 33:33 "$C"
# migrador del sistema de carros (mantenimiento, respaldo previo y migración segura de la base)
docker exec inventawisp-proxy wget -qO- --header "X-Iw-Usuario: admin" --header "X-Iw-Rol: admin" "http://carros/carros/update.php?force=1" \
  | sed -e 's/<[^>]*>/ /g' | tr -s ' \n' | grep -iE "ACTUALIZACI|error|complet" | head -5 || true
echo "Listo. Versión instalada: $(cat "$C/VERSION")"
