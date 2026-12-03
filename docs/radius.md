# RADIUS en InventaWISP (modelo para cualquier instalación)

Acordado con Julio el 2026-12-02. Vale para cualquier empresa que instale InventaWISP, no solo Inventa.

## Principios

1. **InventaWISP es la única fuente de verdad.** Altas, cambios de plan, suspensiones y bajas se hacen en InventaWISP.
   Cada cambio se escribe en las tablas RADIUS de la misma base (`radcheck`, `radreply`, `radusergroup`, `radgroupreply`, `nas`).
2. **FreeRADIUS solo valida.** Corre en su propio contenedor (docker compose, servicio `radius`) y lee esas tablas con el
   módulo `sql`. No guarda nada propio. Las sesiones van a `radacct` y los intentos a `radpostauth`.
3. **Independiente del fabricante.** Cada router/NAS se registra con su marca. El sistema envía los atributos que
   entiende esa marca:
   - MikroTik: `Mikrotik-Rate-Limit`, `Mikrotik-Address-List`, `Framed-Pool`.
   - Huawei, Cisco, Juniper, Ubiquiti, OLT: sus atributos de velocidad equivalentes (diccionarios de FreeRADIUS).
   - Atributos estándar (`Framed-IP-Address`, `Session-Timeout`, `Acct-Interim-Interval`) para todos.
4. **Corte por deuda.** Dos formas, configurables:
   - perfil «moroso»: lista de direcciones o pool con página de aviso, al volver a conectar;
   - desconexión inmediata con CoA o Disconnect-Request (`radclient`, puerto 3799).

## Respaldo si RADIUS falla (sin cortar a nadie)

- Por cada usuario, InventaWISP también crea en el router un secret/usuario local **deshabilitado**, con los mismos datos.
- En cada MikroTik corre un **Netwatch** que vigila la IP del RADIUS:
  - si RADIUS cae: habilita los secrets locales marcados `iw`;
  - si RADIUS vuelve: los deshabilita y la autenticación vuelve a RADIUS.
- No hay conflicto: InventaWISP escribe las dos copias a la vez y con los mismos datos. RADIUS tiene la versión vigente
  y el router tiene la copia de emergencia.
- En equipos de otras marcas se usa su mecanismo de respaldo, como la autenticación local de reserva o `aaa ... local`.

## Proteger y Reparar (Ajustes › Freeradius › Routers)

- **Proteger RADIUS** (escudo): Netwatch `tcp-conn` a la IP de RADIUS puerto 1812 cada 20 s (FreeRADIUS escucha TCP 1812
  solo para este chequeo). Caída → habilita secrets con comentario `#iw-radius`; vuelve → los deshabilita. Marca con
  `#iw-radius` los secrets deshabilitados que existen en RADIUS. Probado en Cayaltí 2026-12-03: caída detectada en ~6 s,
  reconexión local con la misma IP; al volver, reconexión por RADIUS.
- **Reparar** (llave): crea/corrige el servidor RADIUS del router, Use RADIUS + accounting (interim 5m), Incoming CoA 3799,
  renueva el Netwatch si estaba protegido y recopia el modo prueba.
- Cada icono explica al pasar el mouse lo que hará y pide confirmación con el detalle de las reglas.

## Sincronización

- Al importar o resincronizar, InventaWISP compara la base, RADIUS y el router, y muestra las diferencias. Solo corrige
  después de que el usuario las confirma.
- `radacct` da el tráfico y las horas de conexión de cada cliente, para el portal, los informes y los avisos.

## Fases (Inventa)

1. FreeRADIUS en la VM y tablas llenadas desde InventaWISP; prueba con `radtest` y un usuario de prueba. No se toca
   ningún router.
2. Router piloto (Cayaltí): RADIUS, secrets locales deshabilitados y Netwatch de respaldo; prueba de caída de RADIUS.
3. Migración router por router, con OK de Julio en cada uno.

## Administración (Ajustes › Freeradius)

- Estado (Status-Server, no deja rastro) y botones Reiniciar / Detener / Iniciar / Modo debug (60 s con `raddebug`).
  La app deja el pedido en `/opt/inventawisp/actualizaciones/radius.json` y el servicio systemd `inventawisp-radius.path`
  ejecuta `deploy/radius-control.sh` en el servidor (la app no toca docker).
- Pestañas: Log (radius.log, con `auth = yes`: Login OK / Login incorrect, sin contraseñas), Autenticaciones
  (radpostauth, sin guardar la contraseña), Sesiones (radacct: en línea y por rango de fechas) y Debug (contraseñas
  reemplazadas por ********). Las tablas son las mismas que usaba MikroWISP, así que su historial también se ve.
- Logs en `${DATA_DIR}/radius-log` (montado en el contenedor de RADIUS y, solo lectura, en la app).

## Instalador

`deploy/instalar.sh` debe levantar también el servicio `radius` y generar su secreto de NAS en `.env`
(`RADIUS_SECRET`). Ajustes › Freeradius muestra el estado del servicio, los NAS y los últimos intentos.
