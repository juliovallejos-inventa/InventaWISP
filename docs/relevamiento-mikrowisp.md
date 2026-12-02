# Relevamiento del MikroWISP actual (2026-12-01)

## Servidor actual
- Debian 10 (buster), kernel 4.19, 12 vCPU, 15 GB RAM, disco 117 GB (50 GB usados).
- Apache 2.4.38 (80/443, DocumentRoot `/var/www/html`), PHP 7.2 FPM.
- MariaDB 10.3.31, solo en localhost:3306. phpMyAdmin instalado.
- FreeRADIUS, pm2 (Node: sockets/WhatsApp), collectd.
- MikroWISP 6.65, código PHP cifrado (ionCube): no se reutiliza, se lee la BD.

## Base de datos `Mikrowisp6`
107 tablas, volcado ~464 MB. Lo más pesado no es facturación:
`logsistema` 114 MB, `factura_electronica_peru` 103 MB, `mail` 82 MB,
`smsmensajes` 63 MB, `radacct` 61 MB.

| Tabla | Filas | Uso |
|---|---|---|
| usuarios | 4,177 | Clientes (activos, suspendidos, retirados) |
| tblavisouser | 4,177 | Config. de cobro por cliente: día de pago, corte, factura electrónica |
| tblservicios | 3,343 | Servicios de internet, todos PPPoE (`pppuser`/`ppppass`), nodo, plan |
| perfiles | 52 | Planes: velocidad y costo |
| facturas | 63,786 | Cabecera desde 2022-05; estado pagado / No pagado / anulado |
| facturaitems | 68,290 | Detalle de cada factura |
| operaciones | 59,287 | Pagos registrados (casi todos BCP; también Culqi, PagueloFacil, efectivo) |
| saldos | 3,677 | Saldos a favor |
| factura_electronica_peru | 47,438 | Comprobantes SUNAT vía Nubefact |
| server | 7 | Routers MikroTik (uno por POP) |
| zonas | 25 | Zonas geográficas |
| pasarela | 37 | Pasarelas de pago configuradas |

## RADIUS
`radcheck`, `radreply`, `radusergroup` y `nas` están vacías. `radacct` solo tiene
sesiones de 2022-03 a 2023-11. Hoy los PPPoE están como secrets en cada MikroTik;
la migración a RADIUS se hará generando usuarios desde `tblservicios`.

## Sensible
El volcado incluye contraseñas de routers, de usuarios del sistema y de PPPoE.
Nunca se sube al repositorio.
