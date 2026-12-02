#!/usr/bin/env bash
# Aplica una actualización pedida desde InventaWISP (Ajustes › Actualizar sistema). Lo ejecuta systemd en el
# servidor (inventawisp-actualizador.path) cuando aparece /opt/inventawisp/actualizaciones/solicitud.json.
#
# Pasos: verifica firma y versión → respaldo de la base → guarda la versión actual → instala el código nuevo →
# reconstruye → comprueba que responda. Si algo falla, vuelve a la versión anterior.
set -uo pipefail
DIR="${1:-$(cd "$(dirname "$0")/.." && pwd)}"   # systemd lo ejecuta desde una copia en /run y le pasa la carpeta
BASE=/opt/inventawisp/actualizaciones
EST="$BASE/estado.json"
LOG="$BASE/actualizacion.log"
HIST="$BASE/historial.log"
cd "$DIR"

estado() { printf '{"estado":"%s","mensaje":"%s","fecha":"%s"}\n' "$1" "$2" "$(date '+%Y-%m-%d %H:%M:%S')" > "$EST.tmp" && mv "$EST.tmp" "$EST"; echo "$(date '+%F %T') $1: $2" >> "$LOG"; }
[ -f "$BASE/solicitud.json" ] || exit 0
ARCH=$(python3 -c "import json;print(json.load(open('$BASE/solicitud.json'))['archivo'])" 2>/dev/null)
POR=$(python3 -c "import json;print(json.load(open('$BASE/solicitud.json')).get('por',''))" 2>/dev/null)
rm -f "$BASE/solicitud.json"
PKG="$BASE/paquetes/$(basename "$ARCH")"
[ -f "$PKG" ] || { estado error "No encuentro el paquete $ARCH"; exit 1; }

estado en_proceso "Verificando el paquete…"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
tar -xf "$PKG" -C "$TMP" manifest.json paquete.tar.gz paquete.firma 2>/dev/null || { estado error "El archivo no es un paquete de InventaWISP"; exit 1; }
if ! openssl pkeyutl -verify -pubin -inkey "$DIR/app/inventawisp/firma_publica.pem" -rawin -in "$TMP/paquete.tar.gz" -sigfile "$TMP/paquete.firma" >/dev/null 2>&1; then
  estado error "Firma inválida: el paquete no fue firmado por Inventa. No se aplicó."; exit 1
fi
NUEVA=$(python3 -c "import json;print(json.load(open('$TMP/manifest.json'))['version'])")
ACTUAL=$(cat app/inventawisp/VERSION 2>/dev/null || echo 0.0.0)
if ! python3 -c "import sys;v=lambda s:tuple(int(x) for x in s.split('.'));sys.exit(0 if v('$NUEVA')>v('$ACTUAL') else 1)"; then
  estado error "La versión $NUEVA no es más nueva que la instalada ($ACTUAL)."; exit 1
fi

estado en_proceso "Respaldando la base de datos…"
RESP=$(bash deploy/backup.sh 2>>"$LOG") || { estado error "No se pudo respaldar la base. No se aplicó nada."; exit 1; }

estado en_proceso "Guardando la versión $ACTUAL…"
ANT="/opt/inventawisp/versiones/$ACTUAL-$(date +%Y%m%d%H%M%S)"
mkdir -p "$ANT" && tar --exclude='./.env' --exclude='./dist' -cf "$ANT/codigo.tar" -C "$DIR" . || { estado error "No se pudo guardar la versión actual"; exit 1; }

volver() {
  estado en_proceso "$1 Volviendo a la versión $ACTUAL…"
  find "$DIR" -mindepth 1 -maxdepth 1 ! -name '.env' ! -name 'dist' ! -name '.git' -exec rm -rf {} +
  tar -xf "$ANT/codigo.tar" -C "$DIR"
  docker compose up -d --build >>"$LOG" 2>&1
  estado error "$1 Se volvió a la versión $ACTUAL; el sistema sigue funcionando."
  echo "$(date '+%F %T')|$ACTUAL|$NUEVA|error|$POR|$1" >> "$HIST"
  exit 1
}

estado en_proceso "Instalando la versión $NUEVA…"
mkdir -p "$TMP/codigo" && tar -xzf "$TMP/paquete.tar.gz" -C "$TMP/codigo" || volver "El paquete está dañado."
for x in app deploy docker-compose.yml README.md; do
  rm -rf "$DIR/$x"; [ -e "$TMP/codigo/$x" ] && cp -a "$TMP/codigo/$x" "$DIR/$x"
done

estado en_proceso "Reconstruyendo el sistema (puede tardar unos minutos)…"
docker compose up -d --build >>"$LOG" 2>&1 || volver "Falló la reconstrucción."
for i in $(seq 1 45); do
  curl -fs http://127.0.0.1:8000/salud >/dev/null 2>&1 && break
  sleep 2
done
curl -fs http://127.0.0.1:8000/salud >/dev/null 2>&1 || volver "La versión nueva no respondió."
estado ok "Actualizado de $ACTUAL a $NUEVA. Respaldo: $RESP"
echo "$(date '+%F %T')|$ACTUAL|$NUEVA|ok|$POR|$RESP" >> "$HIST"
ls -1dt /opt/inventawisp/versiones/* 2>/dev/null | tail -n +6 | xargs -r rm -rf   # deja las 5 últimas versiones
