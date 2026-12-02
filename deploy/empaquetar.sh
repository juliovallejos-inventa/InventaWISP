#!/usr/bin/env bash
# Arma el paquete instalable/actualizable de InventaWISP: un solo archivo  dist/inventawisp-VERSION.iwp
#
#   Uso (en la VM de Inventa, dentro de la carpeta del sistema):  sudo bash deploy/empaquetar.sh 1.0.1 "Qué cambia"
#
# El .iwp es un tar con:  manifest.json  +  paquete.tar.gz (todo el código)  +  paquete.firma (Ed25519)
# Solo los paquetes firmados con la llave privada de Inventa (/opt/inventawisp/firma/privada.pem) se pueden
# instalar o aplicar como actualización: cada sistema trae la llave pública (app/inventawisp/firma_publica.pem).
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=${1:-}
NOTAS=${2:-""}
LLAVE=${LLAVE_FIRMA:-/opt/inventawisp/firma/privada.pem}
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Uso: sudo bash deploy/empaquetar.sh X.Y.Z \"notas\""; exit 1; }
[ -r "$LLAVE" ] || { echo "No encuentro la llave privada $LLAVE"; exit 1; }
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
# se arma en una copia: la carpeta de trabajo (y el sistema que corre aquí) no cambia de versión
mkdir -p "$TMP/src" && tar --exclude='.env' --exclude='.git' --exclude='dist' --exclude='__pycache__' --exclude='*.pyc' \
    --exclude='*.sql' --exclude='*.sql.gz' -cf - app deploy docker-compose.yml README.md | tar -xf - -C "$TMP/src"
echo "$VERSION" > "$TMP/src/app/inventawisp/VERSION"
tar -czf "$TMP/paquete.tar.gz" -C "$TMP/src" app deploy docker-compose.yml README.md
openssl pkeyutl -sign -inkey "$LLAVE" -rawin -in "$TMP/paquete.tar.gz" -out "$TMP/paquete.firma"
SHA=$(sha256sum "$TMP/paquete.tar.gz" | cut -d' ' -f1)
python3 - "$TMP/manifest.json" "$VERSION" "$SHA" "$NOTAS" <<'PY'
import json, sys, datetime
ruta, ver, sha, notas = sys.argv[1:5]
json.dump({"producto": "InventaWISP", "version": ver, "sha256": sha, "notas": notas,
           "creado": datetime.datetime.now().isoformat(timespec="seconds")}, open(ruta, "w"), ensure_ascii=False, indent=2)
PY
mkdir -p dist
tar -cf "dist/inventawisp-$VERSION.iwp" -C "$TMP" manifest.json paquete.tar.gz paquete.firma
cp deploy/instalar.sh "dist/instalar-inventawisp.sh"
echo "Paquete: $(pwd)/dist/inventawisp-$VERSION.iwp ($(du -h "dist/inventawisp-$VERSION.iwp" | cut -f1))"
echo "Instalador: $(pwd)/dist/instalar-inventawisp.sh"
