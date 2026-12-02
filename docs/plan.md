# Plan de InventaWISP

Stack igual que InventaOLT: Python (FastAPI + Jinja + SQLAlchemy) en Docker.
Base de datos: copia de `Mikrowisp6` en MariaDB 10.11 (contenedor `inventawisp-db`,
10.240.0.29, solo localhost). Las tablas nuevas llevan prefijo `iw_` para no chocar
con las de MikroWISP.

## Fase 1: Núcleo de facturación
1. Login de operadores (los mismos usuarios de la tabla `login`, con clave nueva).
2. Clientes: lista, ficha, configuración de cobro, servicios PPPoE, planes.
3. Facturas: lista y filtros, detalle, PDF, anulación.
4. Pagos: registro manual, pagos masivos por Excel, transacciones y cierre de caja.
5. BCP: subir el CREP de pagos y generar el CREP de deudas desde la web
   (reemplaza la app de escritorio).
6. SUNAT vía Nubefact: boleta o factura al registrar el pago.
7. Cron: crear facturas, mora, recordatorios y corte (al principio solo
   simulación, sin tocar los MikroTik).

## Fase 2: Comunicación
SMS (recordatorios, aviso de corte, pago recibido), tickets de soporte, portal del
cliente (deuda, pagos, reporte de pago, tickets).

## Fase 3: Red
Los PPPoE locales en cada MikroTik siguen siendo lo principal. La migración a
FreeRADIUS es controlada: por cliente o por grupo pequeño, con vuelta atrás inmediata
(se vuelve a habilitar el secret local). Mientras dure, InventaWISP maneja ambos casos:
corte y reconexión por API MikroTik para los PPPoE locales y por RADIUS (CoA) para
los migrados.

## Fase 4: Módulos propios de Inventa (requisitos por definir con Julio)
- Almacén a medida.
- Flota de vehículos.
- Seguimiento de clientes corporativos.
- CRM (prospectos, ventas, seguimiento).

## Cómo se pasa a producción
Las dos plataformas corren en paralelo, comparando resultados, hasta que InventaWISP
cuadre con MikroWISP. Después se apunta la base real y se apagan los cron de
MikroWISP.
