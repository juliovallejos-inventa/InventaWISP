#!/usr/bin/env bash
# Resincroniza la copia de InventaWISP con un volcado nuevo de MikroWISP (BD Mikrowisp6) SIN perder lo propio.
#
#   Uso (en la VM, dentro de ~/inventawisp):  deploy/resincronizar.sh /ruta/Mikrowisp6.sql[.gz]          -> solo muestra el plan
#                                             deploy/resincronizar.sh /ruta/Mikrowisp6.sql[.gz] --si     -> lo ejecuta
#
# Qué hace:
#   1. Respaldo completo de la base actual (deploy/backup.sh).
#   2. Guarda aparte TODAS las tablas propias de InventaWISP (prefijo iw_: ajustes, plantillas nuevas y cuál está en uso,
#      WAN/API de routers, cola SUNAT, lotes BCP, promesas, anuncios, filtros por operador...).
#   3. Detiene la app, carga el volcado de MikroWISP (reemplaza sus tablas: clientes, facturas, pagos, tickets, etc.).
#   4. Devuelve las tablas iw_ tal cual estaban y vuelve a levantar la app.
# Lo que NO conserva: cambios hechos sobre tablas de MikroWISP (p. ej. editar una plantilla ORIGINAL en «formatos»,
# o pagos/facturas registrados de prueba en InventaWISP). Para plantillas usar «＋ Nuevo», que se guarda en iw_plantillas.
# Después de salir en vivo NO se usa: MikroWISP deja de ser la fuente de datos.
set -euo pipefail
cd "$(dirname "$0")/.."
VOLCADO=${1:-}
[ -n "$VOLCADO" ] && [ -f "$VOLCADO" ] || { echo "Falta el volcado: deploy/resincronizar.sh /ruta/Mikrowisp6.sql[.gz] [--si]"; exit 1; }
DIR=/opt/inventawisp/backups
P=$(grep '^MARIADB_ROOT_PASSWORD=' .env | cut -d= -f2)
SQL() { docker exec -i inventawisp-db mariadb -uroot -p"$P" Mikrowisp6 "$@"; }
LEER() { case "$VOLCADO" in *.gz) zcat "$VOLCADO";; *) cat "$VOLCADO";; esac; }

# validaciones del volcado: debe ser de MikroWISP y no traer tablas iw_
TIENE() { (set +o pipefail; LEER | grep -q "$1"); }
TIENE 'CREATE TABLE `usuarios`' || { echo "El volcado no parece de MikroWISP (no trae la tabla usuarios)."; exit 1; }
if TIENE 'CREATE TABLE `iw_'; then echo "El volcado trae tablas iw_: no es un volcado limpio de MikroWISP."; exit 1; fi

IW=$(SQL -N -e "SELECT GROUP_CONCAT(table_name SEPARATOR ' ') FROM information_schema.tables WHERE table_schema='Mikrowisp6' AND table_name LIKE 'iw\\_%'")
ANTES=$(SQL -N -e "SELECT CONCAT((SELECT COUNT(*) FROM usuarios),' clientes, ',(SELECT COUNT(*) FROM facturas),' facturas, última factura ',(SELECT MAX(id) FROM facturas))")
echo "Volcado:            $VOLCADO ($(du -h "$VOLCADO" | cut -f1))"
echo "Base actual:        $ANTES"
echo "Tablas que se conservan (iw_): $IW"
if [ "${2:-}" != "--si" ]; then echo; echo "Modo vista previa: no se cambió nada. Para ejecutar agrega --si"; exit 0; fi

mkdir -p "$DIR"
F=$(date +%d_%m_%Y_%H%M)
echo "1/5 Respaldo completo..."; RESP=$(deploy/backup.sh); echo "    $RESP"
echo "2/5 Guardando tablas iw_..."
docker exec inventawisp-db mariadb-dump -uroot -p"$P" --single-transaction --quick Mikrowisp6 $IW | gzip > "$DIR/iw_tablas_$F.sql.gz"
echo "    $DIR/iw_tablas_$F.sql.gz"
# Ajustes de InventaWISP que viven en tablas de MikroWISP (ej. clave SMTP de Ajustes > Servidor de correo) y los permisos
# de los operadores: se guardan y se devuelven
SQL -N -e "SELECT CONCAT('UPDATE tblconfiguration SET value=', QUOTE(value), ' WHERE setting=', QUOTE(setting), ';') FROM tblconfiguration WHERE setting LIKE 'correo\\_%' OR setting='url_portal'" > "$DIR/iw_conf_$F.sql"
# Permisos de los operadores dados en InventaWISP (módulos nuevos: CRM, Pagos al personal, Carros...) viven en login.acceso
SQL -N -e "SELECT CONCAT('UPDATE login SET acceso=', QUOTE(acceso), ' WHERE id=', id, ';') FROM login" >> "$DIR/iw_conf_$F.sql"
echo "3/5 Deteniendo la app y cargando el volcado de MikroWISP (tarda unos minutos)..."
docker compose stop app
LEER | SQL
echo "4/5 Devolviendo las tablas iw_..."
zcat "$DIR/iw_tablas_$F.sql.gz" | SQL
SQL < "$DIR/iw_conf_$F.sql"
# Los objetos creados por InventaWISP en los MikroTik apuntan a ids de servicio de la base vieja: con los datos nuevos esos ids
# pueden ser de otros clientes. Se guardan aparte (para revisar/limpiar a mano) y se vacía el registro.
SQL -e "CREATE TABLE IF NOT EXISTS iw_mk_objetos_previos LIKE iw_mk_objetos; INSERT INTO iw_mk_objetos_previos SELECT * FROM iw_mk_objetos; DELETE FROM iw_mk_objetos;" 2>/dev/null || true
echo "5/5 Levantando la app..."
docker compose start app
# las tablas RADIUS se derivan de clientes/servicios: se vuelven a llenar desde InventaWISP
sleep 8; docker exec inventawisp-app python -c "from inventawisp import radius; print('RADIUS:', radius.sincronizar())" 2>/dev/null || true
DESPUES=$(SQL -N -e "SELECT CONCAT((SELECT COUNT(*) FROM usuarios),' clientes, ',(SELECT COUNT(*) FROM facturas),' facturas, última factura ',(SELECT MAX(id) FROM facturas))")
IW2=$(SQL -N -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='Mikrowisp6' AND table_name LIKE 'iw\\_%'")
echo
echo "Antes:   $ANTES"
echo "Después: $DESPUES"
echo "Tablas iw_ presentes: $IW2"
echo "Si algo salió mal, restaurar con: zcat $RESP | docker exec -i inventawisp-db mariadb -uroot -p... Mikrowisp6"
