"""Control de acceso por operador, con los mismos permisos que MikroWISP (login.acceso).

- REGLAS asocia cada ruta (método + expresión regular) con el/los permisos que la habilitan
  (basta con tener uno). Una ruta que no está en REGLAS queda libre para cualquier operador con sesión.
- La misma lista sirve para el servidor (se bloquea la acción) y para la pantalla (se ocultan
  los enlaces, botones y opciones del menú que el operador no puede usar).
- Horario de acceso (días y horas) y operador desactivado se revisan en cada pedido.
- El usuario «admin» (id 1) nunca se bloquea, para no quedarse sin acceso al sistema.

Para un módulo nuevo: agregar sus permisos en permisos.SECCIONES y sus rutas aquí.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

from . import phpser
from .db import fila, valor

N = r"\d+"
G, P, A = ("GET",), ("POST",), ("GET", "POST")

# (métodos, patrón de ruta, permisos alternativos)
_R = [
    # ---------------- Gestión de Red
    (G, r"/red/routers", ["gestion_red/router/menu"]),
    (A, r"/red/routers/nuevo", ["gestion_red/router/nuevo"]),
    (G, r"/red/routers/comandos-api(/ip\.json)?", ["gestion_red/router/nuevo", "gestion_red/router/editar"]),
    (A, r"/red/routers/usuarios(/(leer|aplicar|retiros|cancelar)\.json)?", ["gestion_red/router/editar"]),  # además solo rol Administrador (router_usuarios)
    (P, rf"/red/routers/respaldo/{N}/eliminar", ["gestion_red/router/eliminar"]),
    (A, rf"/red/routers/respaldo/{N}(/probar)?", ["gestion_red/router/editar"]),
    (G, rf"/red/routers/respaldo/{N}/(vivo|log)\.json", ["gestion_red/router/editar"]),
    (P, rf"/red/routers/{N}/eliminar", ["gestion_red/router/eliminar"]),
    (A, rf"/red/routers/{N}(/.*)?", ["gestion_red/router/editar"]),
    (G, r"/red/ipv4", ["gestion_red/ipv4/menu"]),
    (A, r"/red/ipv4/nuevo", ["gestion_red/ipv4/nuevo"]),
    (P, rf"/red/ipv4/{N}/eliminar", ["gestion_red/ipv4/eliminar"]),
    (A, rf"/red/ipv4/{N}/escanear", ["gestion_red/ipv4/escanear"]),
    (P, r"/red/ipv4/ping", ["gestion_red/ipv4/escanear"]),
    (G, rf"/red/ipv4/{N}/detalle", ["gestion_red/ipv4/menu"]),
    (A, rf"/red/ipv4/{N}", ["gestion_red/ipv4/editar"]),
    (G, r"/red/monitoreo", ["gestion_red/monitoreo/menu"]),
    (A, r"/red/monitoreo/nuevo", ["gestion_red/monitoreo/nuevo"]),
    (P, rf"/red/monitoreo/{N}/eliminar", ["gestion_red/monitoreo/eliminar"]),
    (A, rf"/red/monitoreo/{N}", ["gestion_red/monitoreo/editar"]),
    (G, r"/red/nap", ["gestion_red/nap/menu"]),
    (A, r"/red/nap/nuevo", ["gestion_red/nap/nuevo"]),
    (P, rf"/red/nap/{N}/eliminar", ["gestion_red/nap/eliminar"]),
    (A, rf"/red/nap/{N}", ["gestion_red/nap/editar"]),
    (G, r"/red/trafico", ["gestion_red/trafico/lista", "gestion_red/trafico/lista_visitadas"]),
    # ---------------- Proformas (proformas.py): cada uno ve las suyas; el código filtra por creador salvo crm/proformas/todas
    (A, r"/erp/proformas(/nueva)?", ["crm/proformas/crear"]),
    (P, r"/erp/proformas/vista", ["crm/proformas/crear"]),
    (G, r"/erp/proformas/doc\.json", ["crm/proformas/crear"]),
    (G, r"/erp/proformas/clientes?\.json", ["crm/proformas/crear"]),
    (P, r"/erp/proformas/cliente-nuevo", ["crm/proformas/crear"]),
    (A, rf"/erp/proformas/{N}(/editar|/pdf|/correo)?", ["crm/proformas/crear"]),
    (G, rf"/erp/proformas/{N}/correo\.json", ["crm/proformas/crear"]),
    (P, rf"/erp/proformas/{N}/(estado|duplicar|eliminar|correo/vista)", ["crm/proformas/crear"]),
    # ---------------- Clientes corporativos (corporativo.py)
    (G, r"/corporativo", ["corporativo/clientes/menu"]),
    (G, r"/corporativo/buscar\.json", ["corporativo/clientes/editar"]),
    (G, rf"/corporativo/cliente/{N}", ["corporativo/clientes/menu"]),
    (P, rf"/corporativo/cliente/{N}/(marcar|desmarcar)", ["corporativo/clientes/editar"]),
    (P, rf"/corporativo/cliente/{N}/contactos(/{N}(/quitar)?)?", ["corporativo/clientes/editar"]),
    (A, rf"/corporativo/cliente/{N}/documentos/nuevo", ["corporativo/documentos/editar"]),
    (A, rf"/corporativo/documentos/{N}/editar", ["corporativo/documentos/editar"]),
    (P, rf"/corporativo/documentos/{N}/(archivo|estado)", ["corporativo/documentos/editar"]),
    (P, rf"/corporativo/documentos/{N}/eliminar", ["corporativo/documentos/eliminar"]),
    (G, r"/corporativo/documentos", ["corporativo/documentos/ver"]),
    # contratos (contratos.py)
    (A, r"/corporativo/contratos/nuevo", ["corporativo/documentos/editar"]),
    (A, rf"/corporativo/contratos/{N}/editar", ["corporativo/documentos/editar"]),
    (G, rf"/corporativo/contratos/{N}(/pdf)?", ["corporativo/documentos/ver"]),
    (G, rf"/corporativo/contratos/borrador/{N}/pdf", ["crm/proformas/crear"]),
    (A, r"/corporativo/actas/nuevo", ["corporativo/documentos/editar"]),
    (A, rf"/corporativo/actas/{N}/editar", ["corporativo/documentos/editar"]),
    (G, r"/corporativo/actas/(servicio|serie)\.json", ["corporativo/documentos/editar"]),
    (G, rf"/corporativo/actas/{N}(/pdf)?", ["corporativo/documentos/ver"]),
    (G, r"/corporativo/actas/blanco/pdf", ["corporativo/documentos/ver"]),
    (G, r"/corporativo/plantillas(/pdf)?", ["corporativo/documentos/ver"]),
    (P, r"/corporativo/plantillas", ["corporativo/empresas/editar"]),
    (G, rf"/corporativo/archivos/{N}", ["corporativo/documentos/ver"]),
    (P, rf"/corporativo/archivos/{N}/eliminar", ["corporativo/documentos/editar"]),
    (G, rf"/corporativo/empresas(/{N}/logo)?", ["corporativo/empresas/ver", "corporativo/empresas/editar"]),
    (P, rf"/corporativo/empresas/{N}(/cuentas(/{N}(/eliminar)?)?)?", ["corporativo/empresas/editar"]),
    # ---------------- ERP (antes CRM): KPI clientes, Reportes de ventas y Personal (RRHH)
    (A, r"/erp/pagos/ajustes", ["crm/planilla/ajustes"]),
    (G, r"/erp/pagos/(cuenta/.*|saldos)", ["crm/planilla/montos"]),
    (G, rf"/erp/pagos/periodo/{N}/excel\.csv", ["crm/planilla/montos"]),
    (G, rf"/erp/pagos/periodo/{N}/archivo(\.txt)?", ["crm/planilla/archivo"]),
    (P, rf"/erp/pagos/periodo/{N}/pagado", ["crm/planilla/pagos"]),
    (P, r"/erp/pagos/periodo/.*", ["crm/planilla/editar"]),
    (P, r"/erp/pagos/mes/.*", ["crm/planilla/editar"]),
    (P, rf"/erp/pagos/linea/{N}/quitar", ["crm/planilla/editar"]),
    (A, rf"/erp/pagos/linea/{N}/pagar", ["crm/planilla/pagos"]),
    (A, r"/erp/pagos/pago/.*", ["crm/planilla/pagos"]),
    (A, r"/erp/pagos/adelantos/.+", ["crm/planilla/adelantos"]),
    (G, r"/erp/pagos.*", ["crm/planilla/menu"]),
    (P, r"/erp/alertas/roles/guardar", ["crm/campo/admin"]),
    (G, r"/erp/alertas/roles", ["crm/campo/admin"]),
    (G, r"/erp/alertas/registro", ["crm/reportes/menu"]),
    (G, r"/erp/seguimiento(\.csv)?", ["crm/reportes/menu", "crm/campo/vendedor", "crm/campo/supervisor", "crm/campo/jefatura", "crm/campo/admin"]),
    (G, r"/erp/reportes/.*\.csv", ["crm/reportes/exportar"]),
    (G, r"/erp/reportes(/.*)?", ["crm/reportes/menu"]),
    (P, r"/erp/finanzas/(pagar|despagar)", ["crm/tesoreria/pagar"]),
    (P, r"/erp/finanzas/.*", ["crm/tesoreria/editar"]),
    (G, r"/erp/finanzas(/.*)?", ["crm/tesoreria/menu"]),
    (G, r"/erp/rendimiento/yo", ["crm/campo/vendedor"]),  # Julio 18/12: solo quien vende (RRHH y coordinación no)
    (G, r"/erp/rendimiento\.csv", ["crm/rendimiento/exportar"]),
    (G, r"/erp/rendimiento(/\d+)?", ["crm/rendimiento/menu"]),
    (G, r"/erp/kpi\.csv", ["crm/kpi/exportar"]),
    (G, r"/erp/kpi", ["crm/kpi/menu"]),
    (A, r"/erp/vendedores(/pasar-todos)?", ["crm/campo/admin"]),
    # Comisiones (Julio 19/12): configurar = admin y jefe de ventas; ver reporte = + supervisor (su equipo); gestión = coordinación
    (A, r"/erp/comisiones/config", ["crm/comisiones/config"]),
    (P, r"/erp/comisiones/config/copiar", ["crm/comisiones/config"]),
    (G, r"/erp/comisiones/calc\.json", ["crm/campo/vendedor", "crm/campo/supervisor", "crm/campo/jefatura", "crm/campo/validar", "crm/comisiones/config"]),
    (P, r"/erp/comisiones/gestion", ["crm/comisiones/gestion"]),
    (P, rf"/erp/comisiones/{N}/anular", ["crm/comisiones/config"]),
    (G, r"/erp/comisiones(\.csv)?", ["crm/comisiones/ver", "crm/comisiones/todas", "crm/comisiones/config"]),
    (G, r"/erp/ventas\.csv", ["crm/ventas/exportar"]),
    (G, r"/erp/ventas", ["crm/ventas/menu"]),
    (P, r"/erp/campo/dni", ["crm/campo/vendedor", "crm/campo/supervisor", "crm/campo/jefatura", "crm/campo/validar"]),
    (A, r"/erp/campo/nuevo", ["crm/campo/vendedor", "crm/campo/supervisor", "crm/campo/jefatura"]),
    (P, rf"/erp/campo/{N}/validar", ["crm/campo/validar"]),
    (P, rf"/erp/campo/{N}/(asignar|iniciar|reprogramar|instalada|avisar)", ["crm/campo/asignar"]),
    (P, rf"/erp/campo/{N}/eliminar-onu", ["crm/campo/anular"]),
    (P, rf"/erp/campo/{N}/anular", ["crm/campo/anular", "crm/campo/vendedor", "crm/campo/supervisor", "crm/campo/jefatura", "crm/campo/admin"]),
    (A, rf"/erp/campo/{N}", ["crm/campo/vendedor", "crm/campo/supervisor", "crm/campo/jefatura", "crm/campo/validar", "crm/campo/asignar", "crm/campo/anular"]),
    (A, rf"/erp/tecnico/{N}(/(iniciar|datos|instalada|reprogramar|cancelar|solicitar|onu\.json|equipo\.json|onu/autorizar|onu/reemplazar|gps))?", ["crm/campo/tecnico", "crm/campo/asignar"]),
    (G, r"/erp/tecnico/pendientes\.json", ["crm/campo/tecnico", "crm/campo/asignar"]),
    (G, r"/erp/solicitudes", ["crm/campo/asignar", "crm/campo/ordenes", "crm/campo/admin"]),
    (P, rf"/erp/solicitudes/{N}/(aprobar|rechazar)", ["crm/campo/asignar", "crm/campo/ordenes", "crm/campo/admin"]),
    (G, r"/erp/tecnico", ["crm/campo/tecnico", "crm/campo/asignar"]),
    (P, r"/erp/organizacion/asignar", ["crm/campo/admin"]),
    (P, r"/erp/organizacion/rol", ["crm/campo/admin", "crm/campo/jefatura"]),
    (A, r"/erp/metas(/guardar|/anual)?", ["crm/campo/jefatura", "crm/campo/admin", "crm/campo/supervisor"]),
    (A, r"/erp/planta(/guardar)?", ["crm/campo/admin", "crm/campo/planta"]),
    (G, rf"/erp/fotos/{N}", ["crm/campo/tecnico", "crm/campo/ordenes", "crm/campo/planta", "crm/campo/admin", "crm/campo/asignar",
                             "crm/campo/validar", "crm/campo/vendedor", "crm/campo/supervisor", "crm/campo/jefatura", "almacen/trabajos/menu"]),
    (A, rf"/erp/fotos/({N}|{N}/eliminar|{N}/editar|(venta|orden)/{N}/(subir|nota))", ["crm/campo/tecnico", "crm/campo/ordenes", "crm/campo/planta", "crm/campo/admin",
                                                              "crm/campo/asignar", "crm/campo/validar", "crm/campo/vendedor", "crm/campo/supervisor",
                                                              "crm/campo/jefatura"]),
    (P, rf"/erp/ordenes/{N}/ubicacion/(aplicar|descartar)", ["crm/campo/ordenes", "crm/campo/admin"]),
    (G, r"/erp/ordenes/cliente\.json", ["crm/campo/ordenes", "crm/campo/admin"]),
    (P, rf"/erp/ordenes/{N}/ubicacion", ["crm/campo/tecnico", "crm/campo/ordenes", "crm/campo/planta", "crm/campo/admin"]),
    (P, rf"/erp/ordenes/{N}/cambio/(aprobar|rechazar)", ["crm/campo/ordenes", "crm/campo/admin"]),  # solo coordinación (Julio 18/12)
    (P, rf"/erp/ordenes/{N}/cambio/pedir", ["crm/campo/tecnico", "crm/campo/ordenes", "crm/campo/admin"]),
    (P, rf"/erp/ordenes/{N}/(iniciar|cerrar|reemplazar|revertir|wifi|reprogramar)", ["crm/campo/tecnico", "crm/campo/ordenes", "crm/campo/admin"]),
    (G, rf"/erp/ordenes/{N}/equipo\.json", ["crm/campo/tecnico", "crm/campo/ordenes", "crm/campo/admin"]),
    (P, rf"/erp/ordenes/{N}/asignar", ["crm/campo/ordenes", "crm/campo/planta", "crm/campo/admin"]),
    (P, rf"/erp/ordenes/{N}/reabrir", ["crm/campo/ordenes", "crm/campo/planta", "crm/campo/admin"]),
    (P, rf"/erp/ordenes/{N}/eliminar", ["crm/campo/planta", "crm/campo/admin"]),
    (P, rf"/erp/ordenes/(nueva|{N}/anular)", ["crm/campo/ordenes", "crm/campo/admin"]),
    (G, r"/erp/ordenes", ["crm/campo/ordenes", "crm/campo/admin"]),
    (G, r"/erp/planta/bandeja", ["crm/campo/planta", "crm/campo/admin"]),
    (G, r"/erp/organizacion", ["crm/campo/admin", "crm/campo/jefatura"]),
    (G, r"/erp/vendedor", ["crm/campo/vendedor"]),
    (G, r"/erp/supervisor", ["crm/campo/supervisor"]),
    (G, r"/erp/jefatura", ["crm/campo/jefatura", "crm/campo/validar", "crm/campo/asignar"]),
    (A, r"/erp/equipos/importar", ["crm/personal/importar"]),
    (P, r"/erp/equipos/asistencia/feriados(/borrar|/cargar)?", ["crm/asistencia/marcar"]),
    (G, r"/erp/equipos/asistencia/feriados", ["crm/asistencia/menu"]),
    (P, r"/erp/equipos/asistencia", ["crm/asistencia/marcar"]),
    (G, r"/erp/equipos/asistencia", ["crm/asistencia/menu"]),
    (P, r"/erp/equipos/rutas(/copiar)?", ["crm/rutas/editar"]),
    (G, r"/erp/equipos/rutas", ["crm/rutas/menu"]),
    (A, rf"/erp/equipos/zonas/(nuevo|importar|{N})", ["crm/zonas/editar"]),
    (G, r"/erp/equipos/zonas", ["crm/zonas/menu"]),
    (A, rf"/erp/equipos/(nuevo|{N})", ["crm/equipos/editar"]),
    (G, r"/erp/equipos", ["crm/equipos/menu", "crm/asistencia/menu", "crm/rutas/menu", "crm/zonas/menu"]),
    # Julio 18/12: documentos de empresa por RUC y boletas (solo RRHH y admin por defecto)
    (G, r"/erp/rrhh/empresas", ["crm/rrhh_docs/ver", "crm/rrhh_docs/ajustes", "crm/boletas/ver"]),
    (G, r"/erp/rrhh/empresas/ruc\.json", ["crm/rrhh_docs/ajustes"]),
    (P, rf"/erp/rrhh/empresas(/{N}/regimen|/regimen/{N}/(quitar|editar))?", ["crm/rrhh_docs/ajustes"]),
    (P, rf"/erp/rrhh/documentos/{N}/editar", ["crm/rrhh_docs/subir"]),
    (P, rf"/erp/rrhh/boletas/{N}/editar", ["crm/boletas/subir"]),
    (G, rf"/erp/rrhh/documentos(/{N}/archivo)?", ["crm/rrhh_docs/ver"]),
    (P, r"/erp/rrhh/documentos", ["crm/rrhh_docs/subir"]),
    (P, rf"/erp/rrhh/documentos/{N}/eliminar", ["crm/rrhh_docs/eliminar"]),
    (P, r"/erp/rrhh/documentos/tipos", ["crm/rrhh_docs/ajustes"]),
    (G, rf"/erp/rrhh/(boletas(/{N}/archivo)?|trabajador/{N})", ["crm/boletas/ver"]),
    (P, rf"/erp/rrhh/(boletas(/masiva)?|trabajador/{N}/tramo(/{N}/(cerrar|quitar))?)", ["crm/boletas/subir"]),
    (P, rf"/erp/rrhh/boletas/{N}/eliminar", ["crm/boletas/eliminar"]),
    (P, rf"/erp/rrhh/ausencias(/{N}/anular)?", ["crm/rrhh/ausencias"]),
    (G, r"/erp/rrhh", ["crm/rrhh/menu"]),
    (A, r"/erp/personal/accesos", ["crm/personal/accesos"]),
    (P, rf"/erp/personal/{N}/acceso", ["crm/personal/accesos"]),
    (P, rf"/erp/personal/{N}/acceso-equipo", ["crm/personal/editar", "crm/personal/accesos"]),
    (P, rf"/erp/personal/{N}/clientes", ["crm/personal/editar"]),
    (G, r"/erp/personal\.csv", ["crm/personal/exportar"]),
    (A, r"/erp/personal/nuevo", ["crm/personal/nuevo"]),
    (P, r"/erp/personal/validar-dni", ["crm/personal/nuevo", "crm/personal/editar"]),
    (P, r"/erp/personal/tipos/.*", ["crm/personal/tipos"]),
    (A, rf"/erp/personal/{N}/eliminar", ["crm/personal/eliminar"]),
    (G, rf"/erp/personal/{N}/brevete", ["crm/personal/brevete"]),
    (A, rf"/erp/personal/{N}", ["crm/personal/editar"]),
    (G, r"/erp/personal", ["crm/personal/menu"]),
    # ---------------- Módulo Carros (control vehicular): permisos de Ajustes › Gestión de personal › Carros
    (G, r"/carros/?", ["modulos/carros/dashboard_view"]),
    (A, r"/carros/vehiculos/nuevo", ["modulos/carros/vehicles_create"]),
    (A, rf"/carros/vehiculos/{N}/(editar|estado)", ["modulos/carros/vehicles_update"]),
    (P, rf"/carros/vehiculos/{N}/eliminar", ["modulos/carros/vehicles_delete"]),
    (A, rf"/carros/vehiculos/{N}/documento/nuevo", ["modulos/carros/documents_create"]),
    (P, rf"/carros/vehiculos/{N}/documento/{N}/eliminar", ["modulos/carros/documents_delete"]),
    (A, rf"/carros/vehiculos/{N}/documento/{N}", ["modulos/carros/documents_update"]),
    (G, rf"/carros/vehiculos/{N}", ["modulos/carros/vehicles_detail"]),
    (G, r"/carros/vehiculos", ["modulos/carros/vehicles_view"]),
    (G, r"/carros/choferes", ["modulos/carros/drivers_view"]),
    (A, r"/carros/mantenimiento/nuevo", ["modulos/carros/maintenance_create"]),
    (P, rf"/carros/mantenimiento/{N}/completar", ["modulos/carros/maintenance_complete"]),
    (A, rf"/carros/mantenimiento/{N}/eliminar", ["modulos/carros/maintenance_delete"]),
    (A, rf"/carros/mantenimiento/{N}", ["modulos/carros/maintenance_update"]),
    (G, r"/carros/mantenimiento", ["modulos/carros/maintenance_view"]),
    (A, r"/carros/caja/nuevo", ["modulos/carros/income_create"]),
    (A, rf"/carros/caja/{N}/anular", ["modulos/carros/income_void"]),
    (A, rf"/carros/caja/{N}", ["modulos/carros/income_update"]),
    (G, r"/carros/caja", ["modulos/carros/income_view"]),
    (A, r"/carros/gastos/nuevo", ["modulos/carros/expenses_create"]),
    (A, rf"/carros/gastos/{N}/anular", ["modulos/carros/expenses_void"]),
    (A, rf"/carros/gastos/{N}", ["modulos/carros/expenses_update"]),
    (G, r"/carros/gastos", ["modulos/carros/expenses_view"]),
    (G, r"/carros/kpi\.csv", ["modulos/carros/kpi_export"]),
    (G, r"/carros/kpi", ["modulos/carros/kpi_view"]),
    (G, r"/carros/reportes(\.csv)?", ["modulos/carros/reports_view"]),
    (A, r"/carros/catalogos.*", ["modulos/carros/catalogs_manage"]),
    (P, r"/carros/ajustes", ["modulos/carros/settings_manage"]),
    (G, r"/carros/archivo/.*", ["modulos/carros/vehicles_detail", "modulos/carros/documents_view", "modulos/carros/expenses_view", "modulos/carros/drivers_view"]),
    (G, r"/red/blacklist(/estado\.json)?", ["gestion_red/blacklist/menu"]),
    (P, r"/red/blacklist/.*", ["gestion_red/blacklist/editar"]),
    (G, r"/red/smartolt", ["gestion_red/inventaolt/menu", "clientes/servicios/editar-servicio"]),
    (P, r"/red/smartolt/vincular", ["gestion_red/inventaolt/registrar"]),
    (P, r"/red/smartolt/ajustes", ["gestion_red/inventaolt/ajustes"]),
    (P, r"/red/smartolt/catalogo/.*", ["gestion_red/inventaolt/ajustes"]),
    (G, r"/red/smartolt/(servicios|clientes)\.json", ["gestion_red/inventaolt/menu", "gestion_red/inventaolt/registrar"]),
    (G, r"/red/smartolt/ficha/\d+\.json", ["gestion_red/inventaolt/menu"]),
    # ---------------- Servicios (planes)
    (G, r"/planes", ["servicios/internet/menu"]),
    (A, r"/planes/nuevo", ["servicios/internet/nuevo"]),
    (P, rf"/planes/{N}/eliminar", ["servicios/internet/eliminar"]),
    (P, rf"/planes/{N}/aplicar-perfil", ["servicios/internet/editar"]),
    (A, rf"/planes/{N}", ["servicios/internet/editar"]),
    (G, r"/planes/promociones", ["servicios/internet/menu"]),
    (A, r"/planes/promociones/(nuevo|[0-9]+)(/eliminar)?", ["servicios/internet/editar", "servicios/internet/nuevo"]),
    (G, r"/planes/voz", ["servicios/voz/menu"]),
    (A, r"/planes/voz/nuevo", ["servicios/voz/nuevo"]),
    (P, rf"/planes/voz/{N}/eliminar", ["servicios/voz/eliminar"]),
    (A, rf"/planes/voz/{N}", ["servicios/voz/editar"]),
    (G, r"/planes/otros", ["servicios/personalizado/menu"]),
    (A, r"/planes/otros/nuevo", ["servicios/personalizado/nuevo"]),
    (A, rf"/planes/otros/{N}/masivo", ["servicios/personalizado/nuevo"]),
    (P, rf"/planes/otros/{N}/eliminar", ["servicios/personalizado/eliminar"]),
    (A, rf"/planes/otros/{N}", ["servicios/personalizado/editar"]),
    # ---------------- Clientes
    (G, r"/clientes", ["clientes/usuarios/menu"]),
    (G, rf"/logs/{N}/cambios", ["clientes/usuarios/menu"]),
    (G, rf"/clientes/{N}/portal", ["clientes/usuarios/menu"]),
    (G, r"/clientes/buscar\.json", ["clientes/usuarios/buscador", "clientes/usuarios/menu"]),
    (A, r"/clientes/nuevo(/.*)?", ["clientes/usuarios/nuevo"]),
    (P, r"/doc/consultar", ["corporativo/clientes/editar", "corporativo/documentos/editar", "corporativo/empresas/editar", "crm/rrhh_docs/ajustes",
                             "ajustes/gestion", "clientes/usuarios/nuevo", "clientes/usuarios/editarsave", "clientes/instalaciones/nuevo-instalacion",
                             "clientes/instalaciones/editar-registro-instalacion", "clientes/instalaciones/editar-instalacion"]),
    (P, r"/clientes/validar-doc", ["clientes/usuarios/nuevo", "clientes/usuarios/editarsave"]),
    (P, r"/clientes/masivo", ["clientes/usuarios/activar"]),
    (P, rf"/clientes/{N}/eliminar", ["clientes/usuarios/eliminar"]),
    (P, rf"/clientes/{N}/estado/(suspender|activar)", ["clientes/usuarios/activar"]),
    (P, rf"/clientes/{N}/estado/retirar", ["clientes/usuarios/retirar"]),
    (P, rf"/clientes/{N}/(datos|editar)", ["clientes/usuarios/editarsave"]),
    (P, rf"/clientes/{N}/cobro", ["clientes/facturacion/configuracion-factura"]),
    (A, rf"/clientes/{N}/servicios/nuevo", ["clientes/servicios/nuevo-servicio"]),
    (P, rf"/clientes/{N}/servicios/{N}/eliminar", ["clientes/servicios/eliminar-servicio"]),
    (P, rf"/clientes/{N}/servicios/{N}/mikrotik", ["clientes/servicios/editar-servicio", "clientes/servicios/nuevo-servicio"]),
    (A, rf"/clientes/{N}/servicios/{N}", ["clientes/servicios/editar-servicio"]),
    (A, rf"/clientes/{N}/voip/nuevo", ["clientes/servicios/nuevo-servicio"]),
    (P, rf"/clientes/{N}/voip/{N}/eliminar", ["clientes/servicios/eliminar-servicio"]),
    (A, rf"/clientes/{N}/voip/{N}", ["clientes/servicios/editar-servicio"]),
    (A, rf"/clientes/{N}/recurrente/nuevo", ["clientes/servicios/nuevo-servicio"]),
    (P, rf"/clientes/{N}/recurrente/{N}/eliminar", ["clientes/servicios/eliminar-servicio"]),
    (A, rf"/clientes/{N}/saldo/nuevo", ["clientes/facturacion/agregar-saldo"]),
    (P, rf"/clientes/{N}/saldo/{N}/eliminar", ["clientes/facturacion/eliminar-saldo"]),
    (A, rf"/clientes/{N}/contrato/nuevo", ["clientes/contrato/nuevo", "clientes/contratos/nuevo"]),
    (P, rf"/clientes/{N}/contrato/{N}/eliminar", ["clientes/contrato/eliminar", "clientes/contratos/eliminar"]),
    (G, rf"/clientes/{N}/documento/nuevo", ["clientes/doc/nuevo-documento"]),
    (G, rf"/clientes/{N}/nota/nueva", ["clientes/doc/nuevo-nota"]),
    (P, rf"/clientes/{N}/notas", ["clientes/doc/nuevo-documento", "clientes/doc/nuevo-nota"]),
    (P, rf"/clientes/{N}/notas/{N}/eliminar", ["clientes/doc/eliminar-documento", "clientes/doc/eliminar-nota"]),
    (A, rf"/clientes/{N}/correo(/nuevo)?", ["clientes/email/nuevo-correo"]),
    (A, rf"/clientes/{N}/sms(/nuevo)?", ["clientes/email/nuevo-sms"]),
    (G, rf"/clientes/{N}(/editar)?", ["clientes/usuarios/editar"]),
    (G, r"/contratos", ["clientes/contratos/menu"]),
    (G, r"/mapa", ["clientes/mapa"]),
    (G, r"/anuncios", ["clientes/anuncios/menu"]),
    (A, r"/anuncios/nuevo", ["clientes/anuncios/nuevo-anuncio"]),
    (P, rf"/anuncios/{N}/eliminar", ["clientes/anuncios/eliminar-anuncio"]),
    (G, r"/instalaciones", ["clientes/instalaciones/menu"]),
    (A, r"/instalaciones/nuevo", ["clientes/instalaciones/nuevo-instalacion"]),
    (P, rf"/instalaciones/{N}/eliminar", ["clientes/instalaciones/eliminar-registro-instalacion", "clientes/instalaciones/eliminar-instalacion"]),
    (G, rf"/instalaciones/{N}/aceptar", ["clientes/instalaciones/aceptar-instalacion"]),
    (G, rf"/instalaciones/{N}/hoja", ["clientes/instalaciones/menu"]),
    (A, rf"/instalaciones/{N}", ["clientes/instalaciones/editar-registro-instalacion", "clientes/instalaciones/editar-instalacion"]),
    (G, r"/correos(/total)?", ["clientes/correo/menu"]),
    (A, r"/correos/nuevo", ["clientes/correo/nuevo-correo-masivo"]),
    (P, r"/correos/reenviar", ["clientes/correo/reenviar-correo-masivo"]),
    (P, rf"/correos/{N}/reenviar", ["clientes/correo/reenviar-correo-masivo", "clientes/email/reenviar-correo"]),
    # ---------------- Tareas
    (G, r"/tareas/(cliente|codigo)\.json", ["tareas/nuevo", "tareas/editar"]),
    (A, r"/tareas/nueva", ["tareas/nuevo"]),
    (P, rf"/tareas/{N}/eliminar", ["tareas/eliminar"]),
    (A, rf"/tareas/{N}", ["tareas/editar"]),
    # ---------------- Finanzas
    (G, r"/facturas", ["finanzas/facturas/menu"]),
    (A, r"/facturas/herramientas(/.*)?", ["finanzas/facturas/herramientas"]),
    (A, r"/facturas/nueva", ["clientes/facturacion/nuevo-factura"]),
    (P, rf"/facturas/{N}/anular", ["finanzas/facturas/anular", "clientes/facturacion/null-factura"]),
    (P, rf"/facturas/{N}/eliminar", ["finanzas/facturas/eliminar", "clientes/facturacion/eliminar-factura"]),
    (A, rf"/facturas/{N}/editar", ["finanzas/facturas/editar", "clientes/facturacion/editar-factura"]),
    (P, rf"/facturas/{N}/cobrar-anterior", ["finanzas/facturas/pagar", "clientes/facturacion/pagar-factura", "finanzas/registrar-pago/pagar"]),
    (G, rf"/facturas/{N}/pagar", ["finanzas/facturas/pagar", "clientes/facturacion/pagar-factura", "finanzas/registrar-pago/pagar"]),
    (G, r"/pagos/nuevo", ["finanzas/registrar-pago/menu"]),
    (P, r"/pagos/nuevo", ["finanzas/registrar-pago/pagar", "finanzas/facturas/pagar", "clientes/facturacion/pagar-factura"]),
    (P, rf"/pagos/promesas/{N}/eliminar", ["finanzas/registrar-pago/promesa"]),
    (A, r"/finanzas/pagos-masivos(/.*)?", ["finanzas/registrar-pago-masivo/menu"]),
    (G, r"/transacciones", ["finanzas/transacciones/menu"]),
    (G, r"/transacciones/resumen", ["finanzas/transacciones/resumen"]),
    (A, rf"/transacciones/{N}/editar", ["finanzas/transacciones/editar", "finanzas/registrar-pago/editar", "clientes/facturacion/editar-pago-factura"]),
    (P, rf"/transacciones/{N}/eliminar", ["finanzas/transacciones/eliminar", "finanzas/registrar-pago/eliminar", "clientes/facturacion/eliminar-pago-factura"]),
    (G, r"/finanzas/estadisticas", ["finanzas/transacciones/estadisticas"]),
    (G, r"/finanzas/ingresos-egresos", ["finanzas/ingresos/nuevo", "finanzas/ingresos/editar", "finanzas/ingresos/eliminar"]),
    (A, r"/finanzas/ingresos-egresos/nuevo", ["finanzas/ingresos/nuevo"]),
    (P, rf"/finanzas/ingresos-egresos/{N}/eliminar", ["finanzas/ingresos/eliminar"]),
    (A, rf"/finanzas/ingresos-egresos/{N}", ["finanzas/ingresos/editar"]),
    (G, r"/finanzas/reportes-pago(/[0-9]+/adjunto)?", ["finanzas/reporte/marcar", "finanzas/reporte/pagar"]),
    (P, r"/bcp/subir", ["modulos/bcp/subir"]),
    (P, rf"/bcp/lote/{N}/eliminar", ["modulos/bcp/eliminar"]),
    (P, rf"/bcp/(item/{N}/enviar|proceso/validar)", ["modulos/bcp/procesar"]),
    (P, rf"/bcp/item/{N}/editar", ["modulos/bcp/editar"]),
    (A, r"/bcp/crep(-generar|/.*)?", ["modulos/bcp/crep"]),
    (P, r"/bcp/ajustes", ["modulos/bcp/ajustes"]),
    (G, r"/bcp", ["modulos/bcp/menu", "modulos/bcp/crep"]),
    (G, r"/bcp(/.*)?", ["modulos/bcp/menu"]),
    (G, r"/modulos/api", ["modulos/api/menu"]),
    (A, r"/sunat(/.*)?", ["ajustes/facturaelectronica"]),
    (G, r"/ciclo", ["modulos/ciclo/menu"]),
    # ---------------- Almacén
    (G, r"/almacen/(catalogo|almacenes|catalogo/carretes|catalogo/carretes/etiqueta|catalogo/categorias|conteos)", ["almacen/productos/menu", "almacen/categorias/menu"]),
    (G, rf"/almacen/(catalogo|catalogo/carretes)/foto/{N}", ["almacen/productos/menu", "almacen/categorias/menu"]),
    (A, r"/almacen/(catalogo|almacenes|catalogo/carretes|conteos)/nuevo", ["almacen/productos/nuevo", "almacen/categorias/nuevo"]),
    (P, rf"/almacen/catalogo/categorias(/{N}|/{N}/eliminar)?", ["almacen/productos/editar", "almacen/categorias/editar"]),
    (G, rf"/almacen/conteos/{N}(/excel|/cruce|/instaladas|/items\.json)?", ["almacen/productos/menu", "almacen/categorias/menu"]),
    (P, rf"/almacen/conteos/{N}/(item|item/{N}/(eliminar|cantidad)|estado|almacen|eliminar)", ["almacen/productos/nuevo", "almacen/productos/editar"]),
    (P, rf"/almacen/(catalogo|almacenes|catalogo/carretes)/{N}/eliminar", ["almacen/productos/eliminar", "almacen/categorias/eliminar"]),
    (A, rf"/almacen/(catalogo|almacenes|catalogo/carretes)/{N}(/fotos|/descargar|/terminar|/foto/{N}/(principal|eliminar))?", ["almacen/productos/editar", "almacen/categorias/editar"]),
    (G, r"/almacen/trabajos", ["almacen/trabajos/menu"]),
    (G, r"/almacen/serie", ["almacen/productos/editar"]),  # Julio 29/12: solo Almacén y admin (coordinación ve el almacén, pero no lo edita)
    (G, r"/almacen/kardex(/movimientos)?", ["almacen/productos/menu", "almacen/categorias/menu"]),
    (G, r"/almacen/kardex/disponible\.json", ["almacen/productos/menu", "crm/campo/tecnico"]),
    (G, rf"/almacen/kardex/producto/{N}", ["almacen/productos/menu", "almacen/categorias/menu"]),
    (A, r"/almacen/kardex/nuevo", ["almacen/productos/nuevo"]),
    (P, r"/almacen/kardex/costos", ["almacen/productos/editar"]),
    (P, rf"/almacen/kardex/mov/{N}/anular", ["almacen/productos/eliminar"]),
    (P, rf"/almacen/conteos/{N}/(aplicar|instaladas)", ["almacen/productos/editar"]),
    (G, rf"/almacen/kardex/mov/{N}", ["almacen/productos/menu", "crm/campo/tecnico"]),
    (P, rf"/almacen/kardex/mov/{N}/recibir", ["almacen/productos/editar", "crm/campo/tecnico"]),
    (G, r"/almacen/mi-stock", ["crm/campo/tecnico"]),
    (G, rf"/almacen/a-cargo/{N}", ["almacen/productos/menu", "crm/personal/editar", "crm/campo/tecnico"]),  # además: suyo, o de su alcance
    (G, r"/almacen/kardex/moviles", ["almacen/productos/menu"]),
    (A, rf"/almacen/consumo/(venta|orden)/{N}(/quitar/{N})?", ["almacen/productos/nuevo", "crm/campo/tecnico"]),
    (A, rf"/erp/recojo/{N}(/reprogramar)?", ["crm/campo/tecnico", "crm/campo/ordenes", "crm/campo/admin"]),
    (P, rf"/erp/recojos/{N}/validar", ["almacen/productos/nuevo"]),
    (P, r"/erp/recojos/(ajustes|crear)", ["crm/campo/ordenes", "crm/campo/admin", "almacen/productos/editar"]),
    (P, rf"/erp/recojos/cliente/{N}/(marcar|retomar)", ["crm/campo/ordenes", "crm/campo/admin"]),
    (G, r"/erp/recojos", ["almacen/productos/menu", "crm/campo/ordenes", "crm/campo/admin", "crm/campo/jefatura"]),
    (G, r"/almacen/tipos", ["almacen/categorias/menu"]),
    (A, r"/almacen/tipos/nuevo", ["almacen/categorias/nuevo"]),
    (P, rf"/almacen/tipos/{N}/eliminar", ["almacen/categorias/eliminar"]),
    (A, rf"/almacen/tipos/{N}", ["almacen/categorias/editar"]),
    (G, r"/almacen(/proveedores)?", ["almacen/productos/menu"]),
    (A, r"/almacen/(proveedores/|accesorios/)?nuevo", ["almacen/productos/nuevo"]),
    (P, rf"/almacen/(proveedores/|accesorios/)?{N}/eliminar", ["almacen/productos/eliminar"]),
    (A, rf"/almacen/(proveedores/|accesorios/)?{N}", ["almacen/productos/editar"]),
    # ---------------- Tickets
    (G, r"/tickets", ["soporte/menu"]),
    (A, r"/tickets/nuevo", ["soporte/nuevo", "clientes/soporte/nuevo-soporte"]),
    (P, rf"/tickets/{N}/eliminar", ["soporte/eliminar", "clientes/soporte/eliminar-soporte"]),
    (P, rf"/tickets/{N}/cerrar", ["soporte/cerrar", "clientes/soporte/cerrar-soporte"]),
    (P, rf"/tickets/{N}/mensaje/{N}/eliminar", ["soporte/remove/respuestas"]),
    (P, rf"/tickets/{N}/(responder|opciones)", ["soporte/editar", "clientes/soporte/editar-soporte"]),
    (G, rf"/tickets/{N}(/.*)?", ["soporte/menu", "soporte/editar", "clientes/soporte/editar-soporte"]),
    # ---------------- Mensajería
    (G, r"/mensajeria/(enviados(/excel)?|recibidos)", ["sms/menu"]),
    (A, r"/mensajeria/envio-unico(/prueba|/enviar)?", ["ajustes/sms"]),
    (A, r"/mensajeria/masivo(/contar)?", ["sms/nuevo"]),
    (P, r"/mensajeria/masivo/\d+/(enviar|cancelar)", ["sms/nuevo"]),
    (A, r"/mensajeria/configuracion(/general|/whatsapp|/botones|/wa-meta|/alertas(/probar)?|/vista\.json)?", ["ajustes/sms"]),
    (P, rf"/mensajeria/enviados/{N}/reenviar", ["sms/reenviar", "clientes/email/reenviar-sms"]),
    # ---------------- Ajustes
    (G, r"/ajustes", ["ajustes/menu"]),
    (A, r"/ajustes/(general|campos|mensajes-factura)(/.*)?", ["ajustes/general"]),
    (A, r"/ajustes/operadores(/.*)?", ["ajustes/gestion"]),
    (A, r"/ajustes/aspecto-usuarios(/permitidos)?", ["ajustes/gestion"]),  # además solo rol Administrador (temas_usuarios._es_admin)
    (A, r"/ajustes/correo(/.*)?", ["ajustes/correo"]),
    (A, r"/ajustes/facturacion", ["ajustes/facturacion"]),
    (A, r"/ajustes/facturacion-electronica", ["ajustes/facturaelectronica"]),
    (A, r"/ajustes/pasarelas(-online)?(/.*)?", ["ajustes/pasarela"]),
    (A, r"/ajustes/plantillas-(formatos|modernas|copias|nuevo)(/.*)?", ["ajustes/plantillas"]),
    (A, r"/ajustes/plantillas(/.*)?", ["ajustes/predeterminada"]),
    (A, r"/ajustes/portal", ["ajustes/portal"]),
    (A, r"/ajustes/tickets(/.*)?", ["ajustes/soporte"]),
    (A, r"/ajustes/zonas(/.*)?", ["ajustes/ubicaciones"]),
    (A, r"/ajustes/sms(/.*)?", ["ajustes/sms"]),
    (A, r"/ajustes/google", ["ajustes/google"]),
    (A, r"/ajustes/alertas-ventas(/detectar)?", ["ajustes/general"]),
    (P, r"/erp/jefatura/telegram(-planta)?", ["ajustes/general"]),
    (A, r"/ajustes/cloud(/.*)?", ["ajustes/cloud"]),
    (A, r"/ajustes/base-datos(/descargar)?", ["ajustes/base-datos"]),
    (A, r"/ajustes/masivos(/contar)?", ["ajustes/cambiomasivo"]),
    (A, r"/ajustes/importar(/.*)?", ["ajustes/importar"]),
    (A, r"/ajustes/crontab", ["ajustes/crontab"]),
    (A, r"/ajustes/facturacion-automatica(/.*)?", ["ajustes/crontab"]),
    (A, r"/ajustes/logs", ["ajustes/log"]),
    (A, r"/ajustes/sistema(/.*)?", ["ajustes/sistema"]),
    (A, r"/ajustes/(servidor|freeradius)(/.*)?", ["ajustes/servidor"]),
    (A, r"/ajustes/actualizar(/.*)?", ["ajustes/actualizar"]),
]
REGLAS = [(set(m), re.compile(f"^{p}$"), perms) for m, p, perms in _R]

_cache: dict[int, tuple[float, dict]] = {}


def datos(op_id: int) -> dict:
    """acceso (dict) + horario del operador, con caché de 30 s."""
    t = _cache.get(op_id)
    if t and time.time() - t[0] < 30:
        return t[1]
    x = fila("SELECT acceso, estado, dia_acceso, inicio_acceso, fin_acceso FROM login WHERE id=:i", i=op_id) or {}
    d = {"acceso": phpser.loads(x.get("acceso") or "") or {}, "estado": int(x.get("estado") or 0),
         "dias": (x.get("dia_acceso") or "1,1,1,1,1,1,1").split(","), "ini": x.get("inicio_acceso") or "00:00",
         "fin": x.get("fin_acceso") or "23:59"}
    _por_defecto(op_id, d["acceso"])
    _cache[op_id] = (time.time(), d)
    return d


# Operadores de MikroWISP (no «Solo ERP»): ven Equipos y Asistencia por defecto mientras no se les guarde ese permiso
# en Gestión personal (Julio 12/12); en esas pantallas solo ven al personal que no está en ningún grupo (rrhh._alcance).
POR_DEFECTO_OPERADOR = ("crm/equipos/menu", "crm/asistencia/menu")


def _por_defecto(op_id: int, acc: dict) -> None:
    if not isinstance(acc, dict) or all(_valor(acc, k) is not _FALTA for k in POR_DEFECTO_OPERADOR):
        return
    try:
        solo = valor("SELECT solo_erp FROM iw_erp_acceso WHERE login_id=:i", i=op_id)
    except Exception:  # noqa: BLE001 - tabla del ERP aún sin crear
        solo = None
    if int(solo or 0):
        return
    for k in POR_DEFECTO_OPERADOR:
        if _valor(acc, k) is _FALTA:
            cur = acc
            for parte in k.split("/")[:-1]:
                if not isinstance(cur.get(parte), dict):
                    cur[parte] = {}
                cur = cur[parte]
            cur[k.split("/")[-1]] = "1"


def olvidar(op_id: int | None = None) -> None:
    if op_id is None:
        _cache.clear()
    else:
        _cache.pop(int(op_id), None)


# Permisos propios de Inventa ISP (no existen en MikroWISP): mientras el operador no los tenga guardados,
# se heredan del permiso de MikroWISP más parecido (así nadie pierde acceso al sincronizar).
HEREDA = {"modulos/bcp/menu": "finanzas/registrar-pago-masivo/menu", "modulos/bcp/subir": "finanzas/registrar-pago-masivo/menu",
          "modulos/bcp/procesar": "finanzas/registrar-pago-masivo/menu", "modulos/bcp/editar": "finanzas/registrar-pago-masivo/menu",
          "modulos/bcp/eliminar": "finanzas/registrar-pago-masivo/menu", "modulos/bcp/crep": "finanzas/registrar-pago-masivo/menu",
          "modulos/bcp/ajustes": "ajustes/pasarela", "modulos/ciclo/menu": "ajustes/facturacion",
          "modulos/api/menu": "ajustes/gestion",
          # INVENTAOLT antes dependía de los permisos de Router: quien no lo tenga guardado conserva lo que tenía
          "gestion_red/inventaolt/menu": "gestion_red/router/menu", "gestion_red/inventaolt/registrar": "gestion_red/router/editar",
          "gestion_red/inventaolt/ajustes": "gestion_red/router/editar",
          "gestion_red/blacklist/menu": "gestion_red/router/menu", "gestion_red/blacklist/editar": "gestion_red/router/editar"}
_FALTA = object()


def _valor(acc: dict, permiso: str):
    d = acc
    for k in permiso.split("/"):
        if not isinstance(d, dict) or k not in d:
            return _FALTA
        d = d[k]
    return d


def tiene(acc: dict, permiso: str) -> bool:
    v = _valor(acc, permiso)
    if v is _FALTA and permiso in HEREDA:
        v = _valor(acc, HEREDA[permiso])
    return v is not _FALTA and str(v) == "1"


def es_libre(op: dict | None) -> bool:
    return bool(op) and int(op.get("id") or 0) == 1


def routers_de(op: dict | None):
    """«Permisos Router» del operador (login.nodo, como MikroWISP): None = todos; si no, lista de ids de router (server.id)."""
    if not op or es_libre(op):
        return None
    v = str(valor("SELECT nodo FROM login WHERE id=:i", i=int(op.get("id") or 0)) or "").strip()
    if not v or "%" in v:
        return None
    ids = [int(x) for x in v.split(",") if x.strip().isdigit()]
    return ids or None


def sql_routers(op: dict | None, col_cliente: str, sin_cliente_ok: bool = False) -> str:
    """Condición SQL «el cliente está en alguno de mis routers» ('' si ve todos). col_cliente = columna con el id del cliente."""
    ids = routers_de(op)
    if ids is None:
        return ""
    cond = f"EXISTS (SELECT 1 FROM tblservicios rr WHERE rr.idcliente={col_cliente} AND rr.nodo IN ({','.join(map(str, ids))}))"
    return f"({col_cliente}=0 OR {col_cliente} IS NULL OR {cond})" if sin_cliente_ok else cond


def cliente_permitido(op: dict | None, cid: int) -> bool:
    ids = routers_de(op)
    return ids is None or not cid or bool(valor(
        f"SELECT COUNT(*) FROM tblservicios WHERE idcliente=:c AND nodo IN ({','.join(map(str, ids))})", c=int(cid)))


def en_horario(op: dict) -> tuple[bool, str]:
    if es_libre(op):
        return True, ""
    d = datos(int(op["id"]))
    if not d["estado"]:
        return False, "Tu usuario está desactivado."
    ahora = datetime.now()
    dia = (ahora.weekday() + 1) % 7  # 0 = domingo, como en Gestión de personal
    if dia < len(d["dias"]) and d["dias"][dia] != "1":
        return False, "Tu usuario no tiene acceso al sistema este día."
    hm = ahora.strftime("%H:%M")
    if not (d["ini"] <= hm <= d["fin"]):
        return False, f"Tu horario de acceso es de {d['ini']} a {d['fin']}."
    return True, ""


def regla(metodo: str, ruta: str):
    for ms, rx, perms in REGLAS:
        if metodo in ms and rx.match(ruta):
            return perms
    return None


def puede(op: dict | None, metodo: str, ruta: str) -> bool:
    if not op:
        return False
    if es_libre(op):
        return True
    perms = regla(metodo, ruta)
    if perms is None:
        return True
    acc = datos(int(op["id"]))["acceso"]
    return any(tiene(acc, p) for p in perms)


def puede_permiso(op: dict | None, permiso: str) -> bool:
    if es_libre(op):
        return True
    return bool(op) and tiene(datos(int(op["id"]))["acceso"], permiso)


def negadas(op: dict | None) -> list[list[str]]:
    """Reglas que el operador NO tiene, para ocultar enlaces y botones en la pantalla: [[métodos, patrón], ...]."""
    if not op or es_libre(op):
        return []
    acc = datos(int(op["id"]))["acceso"]
    return [["|".join(sorted(m)), f"^{p}$"] for m, p, perms in _R if not any(tiene(acc, x) for x in perms)]


def reglas_js(op: dict | None) -> list:
    """Todas las reglas en orden con su resultado para este operador: [[métodos, patrón, permitido], ...]."""
    if not op or es_libre(op):
        return []
    acc = datos(int(op["id"]))["acceso"]
    return [["|".join(sorted(m)), f"^{p}$", any(tiene(acc, x) for x in perms)] for m, p, perms in _R]
