# Mapa funcional de MikroWISP: lo que usa Inventa (2026-12-01)

Recorrido del panel admin en modo lectura. Marcamos qué entra en InventaWISP.

## Lo que sí se usa (alcance de InventaWISP)

### 1. Clientes
- Lista por estado (activos, suspendidos, retirados), ficha con pestañas: Resumen,
  Servicios, Facturación, Tickets, Email & SMS, Documentos, Estadísticas, Log.
- Datos: nombre, DNI/RUC, dirección, teléfonos, correo, ubicación (25 zonas),
  código de pago, campos extra (Vendedor, Teléfonos, Origen).
- Resumen: próximo día de pago, fecha de creación de factura, avisos, próximo corte,
  deuda actual y saldo a favor.

### 2. Configuración de cobro por cliente (`tblavisouser`)
Valores típicos de Inventa:
- Postpago (mes vencido), día de pago 01, factura creada 8 días antes (~día 23-24).
- Impuesto incluido (IGV 18 % dentro del precio).
- Días de gracia 3, corte con 1 mes vencido, sin bajada de velocidad.
- Mora y reconexión activables por cliente.
- Factura electrónica activada: DNI/RUC, operación GRAVADA, emisión automática
  **al registrar el pago**.
- Avisos por SMS: nueva factura, recordatorio 7 días antes y 1 día antes.

### 3. Planes (`perfiles`)
Nombre, velocidad bajada/subida, precio, conteo de activos y suspendidos.

### 4. Facturas
- Lista filtrable por fecha (emisión o vencimiento), router/POP y estado (no pagadas,
  pagadas, anuladas). Columnas: nº, nº legal, tipo, cliente, emisión, vencimiento,
  total, saldo, forma de pago, documento, estado; detalle con ítems.
- Numeración fiscal correlativa (siguiente nº fiscal 59592), asignada al pagar.
- Mora ("Mora factura vencida") y reconexión ("Reconexión del servicio por Corte")
  como ítems adicionales.

### 5. Pagos
- Registrar pago: buscar cliente o nº de comprobante.
- Pagos masivos: plantilla Excel, búsqueda por DNI, ID de factura o ID de cliente.
- Transacciones: filtros por forma de pago, operador, fechas, POP, zona; totales
  cobrado / comisión / neto; resumen en PDF.
- Formas de pago reales: BCP (~98 %), efectivo oficina, Culqi, PagueloFacil.
- Reportes de pago enviados desde el portal del cliente.
- Otros ingresos y egresos; estadísticas mensuales por POP.

### 6. Recaudación BCP (app de escritorio propia, C#)
`Desktop/Aplicacion BCP Mikrowisp`:
- Lee el archivo CREP .txt de pagos del BCP (código cliente, nº factura, fecha y hora,
  nº de operación, monto) y marca cada factura como pagada llamando a la API de
  MikroWISP `POST /api/v1/PaidInvoice`.
- Genera el archivo CREP de deudas (desde Excel) para subirlo al BCP, con mora de 2.5
  antes del día 23.
- InventaWISP debe hacer las dos cosas directo desde la web.

### 7. Facturación electrónica SUNAT
Boletas y facturas vía Nubefact (series, token API). Lista con fecha, tipo, nº, razón
social, RUC/DNI, IGV, total y estado SUNAT.

### 8. Tareas programadas (cron)
- 02:30 aplicar corte (suspender morosos en el MikroTik)
- 03:30 crear facturas y aplicar mora
- 04:30 aviso en pantalla
- 08:30 / 13:30 / 17:00 recordatorios de pago 1, 2 y 3
- 11:55 backup

### 9. Ajustes de facturación
Moneda Sol (S/.), "Validar pago", enviar recibo al pagar, SMS al suspender, al pagar
y de bienvenida, no facturar suspendidos.

## Lo que no se usa o queda fuera por ahora
AFIP, SII y los demás países; ~40 pasarelas de pago extranjeras; hotspot y fichas;
VoIP; almacén; monitoreo y tráfico; blacklist; Trapemn; SmartOLT (ya está en
InventaOLT); Zendesk; OneSignal; Telegram; anuncios; mapa.

## Pendiente de decidir
- SMS: proveedor actual (tablas `smsconfig`, `smsmensajes`).
- Tickets de soporte (1,406 abiertos): ¿entran en InventaWISP o no?
- Portal del cliente (`/cliente`).
