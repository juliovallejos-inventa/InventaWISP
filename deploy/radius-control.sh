#!/usr/bin/env bash
# Atiende pedidos de Ajustes › Freeradius (archivo /opt/inventawisp/actualizaciones/radius.json): reiniciar, iniciar,
# detener o modo debug (60 s con raddebug, sin cortar el servicio). Lo ejecuta systemd (inventawisp-radius.path).
set -uo pipefail
BASE=/opt/inventawisp/actualizaciones
SOL="$BASE/radius.json"
EST="$BASE/radius_estado.json"
DIR="$(cd "$(dirname "$0")/.." && pwd)"
DD=$(grep "^DATA_DIR=" "$DIR/.env" 2>/dev/null | cut -d= -f2)
LOGDIR=${DD:-/opt/inventawisp/data}/radius-log
[ -f "$SOL" ] || exit 0
ACC=$(python3 -c "import json;print(json.load(open('$SOL')).get('accion',''))" 2>/dev/null)
rm -f "$SOL"
fin() { printf '{"accion":"%s","resultado":"%s","fecha":"%s"}\n' "$ACC" "$1" "$(date '+%Y-%m-%d %H:%M:%S')" > "$EST"; }
case "$ACC" in
  reiniciar) docker restart inventawisp-radius >/dev/null 2>&1 && fin "Reiniciado" || fin "No se pudo reiniciar";;
  detener)   docker stop inventawisp-radius >/dev/null 2>&1 && fin "Detenido" || fin "No se pudo detener";;
  iniciar)   (cd "$DIR" && docker compose --profile radius up -d radius >/dev/null 2>&1) && fin "Iniciado" || fin "No se pudo iniciar";;
  debug)     fin "Debug en curso (60 s)…"
             # las contraseñas se ocultan antes de guardar el debug
             timeout 70 docker exec inventawisp-radius raddebug -t 60 2>&1 \
               | sed -E 's/((User|Cleartext|CHAP)-Password[^=]*(=|:=|==) *).*/\1"********"/' > "$LOGDIR/debug.log"
             fin "Debug terminado";;
  *)         fin "Acción desconocida";;
esac
