# InventaWISP

Sistema propio de facturación para reemplazar el uso actual de MikroWISP en Inventa.
Trabaja sobre la misma base de datos (`Mikrowisp6`, MariaDB) y luego migrará los
clientes PPPoE de los MikroTik a RADIUS.

- `deploy/proxmox-crear-vm.sh`: crea la VM Debian 13 en Proxmox (10.240.0.29).
- `docs/relevamiento-mikrowisp.md`: cómo está montado el MikroWISP actual.
