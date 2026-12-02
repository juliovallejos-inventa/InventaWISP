# Inventario de pantallas de MikroWISP (panel admin, 2026-12-01)

Recorrido de las 34 secciones del menú, en solo lectura. Para cada una: columnas,
botones y filtros. Sirve de guía para que InventaWISP tenga lo mismo.

## Gestión de Red
| Pantalla | Columnas | Acciones / filtros |
|---|---|---|
| Routers (7) | ID, Nombre, IP, Modelo, Versión, Clientes, Estado | Nuevo, Editar, Eliminar, Reparar Router, Modo mantenimiento |
| SMARTOLT | (integración externa; Inventa usa InventaOLT) | — |
| Redes IPv4 (40) | ID, Nombre, Red, Uso IPs, CIDR, Router, Tipo | Nuevo, Editar, Detalles de red, Escanear red, Eliminar |
| Monitoreo (0) | ID, Nombre, Equipo, IP, Estado, Online, Activos, Suspendidos | Nuevo |
| Cajas NAP (0) | ID, Nombre, Ubicación, Coordenadas, Puertos, Detalles | Nuevo |
| Tráfico | #, Cliente, IP, Descarga, Subida, User PPP, Fecha, Tiempo, MAC, Router | Filtros Router, Zona, año |

## Servicios
| Internet (52) | ID, Nombre, Descarga Kbps, Subida Kbps, Precio, Activos, Suspendidos | Nuevo, Editar, Eliminar |
|---|---|---|
| Voz (0) | ID, Nombre, Precio, Activos, Suspendidos, Retirados | Nuevo |
| Personalizado (3) | Nombre, Precio, Impuesto %, Activos, Suspendidos, Retirados | Nuevo, Agregar masivo, Editar, Eliminar |

## Clientes
| Usuarios | Nombre, IP, Fecha suspendido, Deuda actual, Móvil, Router, Instalado, Cédula, User PPP, Total cobrar, Zona, Vendedor | Estado (Todos/Activos/Suspendidos/Retirados/Online), Buscar por campo, Nuevo, Filtrar, Suspender/Activar/Eliminar seleccionados, Retirar |
|---|---|---|
| Mapa clientes | — | Router, Emisor, Ubicación |
| Anuncios | ID, Cliente, Fecha, Router, Tipo, Plantilla | Nuevo, Eliminar |
| Notificaciones push | Cliente, Device, App, Fecha… | Nuevo, Reenviar |
| Instalaciones (1,562 hist.) | ID, Cliente, Ubicación, Fecha, Cédula, Fecha instalación, Teléfono, Móvil, Correo, Dirección, Notas, Vendedor, Técnico, Estado | Nuevo, Editar, Aceptar instalación, Enviar SMS, Materiales, Imprimir hoja |
| Contratos | #, Cliente, Finaliza, Nº, Título, Creado, Inicio, Duración, Firmado, Estado | Estado, Zona |
| Correos (32) | ID, Cliente, Asunto, Fecha, Remitente, Destinatario, Estado | Ver, Reenviar |

## Tareas
Calendario de tareas.

## Finanzas
| Facturas | Nº factura, Nº legal, Tipo, Cliente, Emitido, Vencimiento, Total, Saldo, Forma de pago, Nº identificación, Estado | Vencimiento/Emitido + rango, Router, Estado; Agregar/Editar/Eliminar pago, Editar factura, Anular; resumen Pagadas/No pagadas/Vencidas |
|---|---|---|
| Registrar pago | Buscar cliente / Nº comprobante | — |
| Pagos masivos | Plantilla Excel; buscar por DNI, ID factura o ID cliente | Iniciar |
| Transacciones | ID, Cliente, # Factura, # Legal, # Transacción, Tipo, Fecha y hora, Cobrado | Tipo pago, Operador, Fechas, Router, Horario, Ubicación; Resumen PDF; Editar/Eliminar pago; totales cobrado/comisión/neto |
| Otros ingresos y egresos | ID, Referencia, Fecha, Monto, Tipo, Proveedor, Operador, Router, Descripción | Nuevo |
| Reportes de pago (portal) | ID, Cliente, Asunto, Monto, Fecha pago, # Operación, Enviado, Estado | — |
| Facturación electrónica | Fecha, Tipo, Nº doc, Razón social, RUC/DNI, Nº documento, IGV, Total, Estado | Ver factura |
| Estadísticas | #, Mes, Cobrado, Comisión, Ingresos, Egresos, Total op., Bruto, Neto | Router, Año |

## Almacén
| Tipos de productos (3) | ID, Producto, Descripción, Tipo, Impuesto %, Disponibles | Nuevo, Editar, Eliminar |
|---|---|---|
| Proveedores (1) | ID, Proveedor, Email, Teléfono, Dirección | Nuevo, Editar, Eliminar |
| Productos | ID, Producto, Proveedor, Nº serie, MAC, Costo, Estado, Cliente, Ingreso, Salida; accesorios | Estado (Disponible/No disponible/Comodato), Categoría; Subir |

## Tickets
Abiertos / Respondidos / Cerrados: Nº, Departamento, Remitente, Asunto, Técnico, Fecha, Ubicación, Abierto por, Última respuesta.
Filtros: Todos / Mis tickets; departamentos Soporte técnico, Ventas, Quejas y sugerencias, Cobranza, Retenciones, Renovaciones, Baja de servicio.
Acciones: Nuevo, Ver, Vista previa, Cerrar, Eliminar.

## Mensajería
| SMS enviados (208) | ID, Cliente, Fecha, Nº destino, Estado, Gateway, Mensaje | Reenviar |
|---|---|---|
| SMS recibidos | ID, Cliente, Fecha, Nº móvil, Estado, Mensaje | Nuevo |
| Chat WhatsApp | Número, Mensaje | Enviar |
