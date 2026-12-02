#!/usr/bin/env bash
# Instalador de InventaWISP en un servidor nuevo (Debian 12 o 13, con acceso a internet).
#
#   sudo bash instalar-inventawisp.sh inventawisp-X.Y.Z.iwp --volcado /ruta/Mikrowisp6.sql.gz [--dominio wisp.miempresa.com]
#
# InventaWISP trabaja sobre la base de MikroWISP: el volcado es la copia de la base «Mikrowisp6» de tu MikroWISP
# (mysqldump). Los usuarios y claves para entrar son los mismos de MikroWISP.
# Qué hace: verifica la firma del paquete → instala Docker y firewall → copia el sistema a /opt/inventawisp/sistema →
# crea claves aleatorias (.env) → carga tu base → levanta el sistema con HTTPS → activa respaldo diario y actualizador.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Ejecuta con sudo"; exit 1; }
PKG=""; VOLCADO=""; DOMINIO=""; DESTINO=/opt/inventawisp/sistema
while [ $# -gt 0 ]; do
  case "$1" in
    --volcado) VOLCADO=$2; shift 2;; --dominio) DOMINIO=$2; shift 2;; --destino) DESTINO=$2; shift 2;;
    *.iwp) PKG=$1; shift;; *) echo "Opción desconocida: $1"; exit 1;;
  esac
done
[ -f "$PKG" ] || { echo "Uso: sudo bash $0 inventawisp-X.Y.Z.iwp --volcado Mikrowisp6.sql.gz [--dominio midominio]"; exit 1; }
[ -f "$VOLCADO" ] || { echo "Falta --volcado: la copia de la base de tu MikroWISP (.sql o .sql.gz)"; exit 1; }
[ -e "$DESTINO/.env" ] && { echo "Ya hay una instalación en $DESTINO. Para actualizar usa Ajustes › Actualizar sistema."; exit 1; }
apt-get update -y >/dev/null && apt-get install -y openssl python3 curl rsync >/dev/null

echo "1/7 Verificando el paquete…"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
tar -xf "$PKG" -C "$TMP" manifest.json paquete.tar.gz paquete.firma
cat > "$TMP/pub.pem" <<'PUB'
-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEACuTO3TTLteVYb/ZSOxt4ZZueCPQt60nuMMuANy693g8=
-----END PUBLIC KEY-----
PUB
openssl pkeyutl -verify -pubin -inkey "$TMP/pub.pem" -rawin -in "$TMP/paquete.tar.gz" -sigfile "$TMP/paquete.firma" >/dev/null \
  || { echo "Firma inválida: este paquete no es un InventaWISP original."; exit 1; }
VER=$(python3 -c "import json;print(json.load(open('$TMP/manifest.json'))['version'])")
echo "    InventaWISP $VER (firma válida)"

echo "2/7 Copiando el sistema a $DESTINO…"
mkdir -p "$DESTINO" && tar -xzf "$TMP/paquete.tar.gz" -C "$DESTINO"
cd "$DESTINO"

echo "3/7 Instalando Docker, firewall y hora de Lima…"
bash deploy/install.sh >/dev/null

echo "4/7 Creando claves (.env)…"
aleatorio() { openssl rand -hex 24; }
IP=$(hostname -I | awk '{print $1}')
cat > .env <<EOF
MARIADB_ROOT_PASSWORD=$(aleatorio)
MARIADB_PASSWORD=$(aleatorio)
APP_SECRET=$(openssl rand -hex 32)
RADIUS_SECRET=$(openssl rand -hex 16)
RADIUS_DB_PASS=$(aleatorio)
COMPOSE_PROFILES=radius
DOMINIO_WEB=${DOMINIO:-$IP}
DATA_DIR=/opt/inventawisp/data
EOF
chmod 600 .env

echo "5/7 Cargando tu base de MikroWISP (puede tardar varios minutos)…"
docker compose up -d db >/dev/null
for i in $(seq 1 60); do docker inspect -f '{{.State.Health.Status}}' inventawisp-db 2>/dev/null | grep -q healthy && break; sleep 3; done
P=$(grep '^MARIADB_ROOT_PASSWORD=' .env | cut -d= -f2)
case "$VOLCADO" in *.gz) zcat "$VOLCADO";; *) cat "$VOLCADO";; esac | docker exec -i inventawisp-db mariadb -uroot -p"$P" Mikrowisp6
# usuario de base para FreeRADIUS: solo lee usuarios/routers y escribe sesiones (docs/radius.md)
RP=$(grep '^RADIUS_DB_PASS=' .env | cut -d= -f2)
docker exec -i inventawisp-db mariadb -uroot -p"$P" <<SQL
CREATE USER IF NOT EXISTS 'radius'@'%' IDENTIFIED BY '$RP';
GRANT SELECT ON Mikrowisp6.radcheck TO 'radius'@'%'; GRANT SELECT ON Mikrowisp6.radreply TO 'radius'@'%';
GRANT SELECT ON Mikrowisp6.radusergroup TO 'radius'@'%'; GRANT SELECT ON Mikrowisp6.radgroupcheck TO 'radius'@'%';
GRANT SELECT ON Mikrowisp6.radgroupreply TO 'radius'@'%'; GRANT SELECT ON Mikrowisp6.nas TO 'radius'@'%';
GRANT SELECT, INSERT, UPDATE ON Mikrowisp6.radacct TO 'radius'@'%'; GRANT INSERT ON Mikrowisp6.radpostauth TO 'radius'@'%';
FLUSH PRIVILEGES;
SQL

echo "6/7 Levantando InventaWISP…"
docker compose up -d --build >/dev/null
for i in $(seq 1 60); do curl -fs http://127.0.0.1:8000/salud >/dev/null 2>&1 && break; sleep 3; done
docker exec inventawisp-app python -c "from inventawisp import radius; print('RADIUS:', radius.sincronizar())" || true

echo "7/7 Activando respaldo diario y actualizador…"
bash deploy/instalar-servicios.sh >/dev/null
echo
echo "Listo: InventaWISP $VER instalado."
echo "  Entra en https://${DOMINIO:-$IP} con tu usuario y contraseña de MikroWISP."
echo "  Certificado del servidor (para instalarlo en tus equipos): http://${DOMINIO:-$IP}/inventawisp-raiz.crt"
echo "  Respaldos: /opt/inventawisp/backups (todos los días 11:55)."
echo "  Actualizaciones: Ajustes › Actualizar sistema (sube el archivo .iwp que te envíe Inventa)."
