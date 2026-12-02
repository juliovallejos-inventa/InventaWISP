# Cómo se comporta MikroWISP (deducido del log del sistema, oct–nov 2026)

El código PHP de MikroWISP (1,581 archivos) está cifrado con ionCube, así que el
comportamiento se reconstruye a partir de la base de datos, la interfaz y el log
`logsistema` (quién hizo qué y cuándo). Conteos de oct-2026 a hoy.

## Lo que hacen las tareas automáticas (cron, operador 0)
| Acción | Veces | Qué significa para InventaWISP |
|---|---|---|
| Notificación de pago enviada (SMS) | 4,003 | Recordatorios #1 y #2 por SMS |
| Nueva factura de servicios creada | 2,617 | Ciclo mensual (día 23-24) |
| Boleta electrónica | 2,196 | El comprobante SUNAT se emite **por cron**, en lote, después del pago |
| Servicio suspendido | 1,061 | Corte automático (día 4, 02:30) |
| SMS de corte generado | 1,009 | SMS al suspender |
| Servicio activado | 629 | Reactivación automática al pagar |
| Error: sin correo / sin móvil | 423 | Clientes sin datos de contacto |
| Error al crear factura automática | 81 | Revisar casos (vencimiento vacío) |
| Router conectado / desconectado | 14 | Monitoreo de los 7 routers |

## Lo que hacen los operadores (y la API)
| Acción | Veces | Nota |
|---|---|---|
| SMS confirmación de pago | 2,530 | Al registrar pago |
| Factura pagada vía API | 2,504 | Pagos BCP del procesador externo (`PaidInvoice`) |
| Servicio activado (manual) | 392 | |
| Servicio editado / agregado | 232 | |
| Nuevo cliente registrado | 99 | |
| Pre registro → enviado a instalación → cliente agregado desde Instalaciones | 84 / 69 / 69 | Flujo de alta: pre registro, instalación, cliente |
| Cambio en configuración de facturación | 96 | |
| Factura editada / eliminada | 57 | |
| Tickets (nuevo, respuesta, cierre) | 43 | |
| Cliente retirado | 11 | |

## Conclusiones para el diseño
1. Al pagar: factura pagada → SMS de confirmación → si estaba suspendido, se activa en el
   MikroTik → la boleta/factura electrónica la emite el cron después.
2. El alta de clientes pasa por **Instalaciones** (pre registro → instalación → cliente).
3. Hay que mantener el log de actividad con el mismo detalle (cliente, operador, acción).
