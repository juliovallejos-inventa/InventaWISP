"""Permisos de operador, con la misma estructura que MikroWISP (login.acceso, PHP serialize).

Cada sección es (titulo, [(titulo_columna, [(ruta, etiqueta)])]); la ruta es la lista de llaves
dentro de acceso, p.ej. ("gestion_red", "router", "menu"). Activado = "1", desactivado = "".
"""
from . import phpser

M, N, E, D = "Acceso menú", "Nuevo", "Eliminar", "Editar"


def _g(base, pares):
    return [((*base, k), t) for k, t in pares]


_CRUD = [("menu", M), ("nuevo", N), ("eliminar", E), ("editar", D)]

# Módulo Carros (Control Vehicular): los mismos permisos del sistema de carros; los usuarios y sus permisos se manejan aquí.
CARROS = [('General', [('dashboard.view', 'Ver panel principal'), ('kpi.view', 'Ver indicadores KPI'), ('kpi.export', 'Exportar indicadores KPI'), ('help.view', 'Consultar ayuda')]), ('Vehículos', [('vehicles.view', 'Ver vehículos'), ('vehicles.detail', 'Ver detalle de vehículos'), ('vehicles.create', 'Crear vehículos'), ('vehicles.update', 'Editar vehículos'), ('vehicles.delete', 'Eliminar vehículos')]), ('Choferes', [('drivers.view', 'Ver choferes (se registran en ERP › Personal)')]), ('Documentos', [('documents.view', 'Ver SOAT y revisiones'), ('documents.create', 'Registrar documentos'), ('documents.update', 'Editar documentos'), ('documents.delete', 'Eliminar documentos')]), ('Mantenimiento', [('maintenance.view', 'Ver mantenimientos'), ('maintenance.create', 'Registrar mantenimientos'), ('maintenance.update', 'Editar mantenimientos'), ('maintenance.complete', 'Marcar como realizado'), ('maintenance.delete', 'Eliminar con motivo')]), ('Caja', [('income.view', 'Ver Caja'), ('income.create', 'Registrar ingresos'), ('income.update', 'Editar ingresos'), ('income.void', 'Anular ingresos')]), ('Gastos', [('expenses.view', 'Ver gastos'), ('expenses.create', 'Registrar gastos'), ('expenses.update', 'Editar gastos'), ('expenses.void', 'Anular gastos')]), ('Consultas', [('history.view', 'Ver historial'), ('reports.view', 'Ver reportes'), ('audit.view', 'Ver auditoría')]), ('Cuenta', [('profile.view', 'Ver perfil'), ('profile.update', 'Editar perfil')]), ('Administración', [('data.import', 'Importar datos desde Excel'), ('data.export', 'Exportar datos a Excel'), ('catalogs.manage', 'Gestionar catálogos'), ('settings.manage', 'Gestionar configuración'), ('system.manage', 'Diagnóstico de archivos'), ('backups.manage', 'Respaldar y restaurar'), ('system.update', 'Actualizar el sistema'), ('admin.access', 'Acciones administrativas protegidas')])]


def _carros():
    return [("Carros · " + g, _g(("modulos", "carros"), [(k.replace(".", "_"), t) for k, t in its])) for g, its in CARROS]


SECCIONES = [
    ("Gestión de Red", [
        ("Router", _g(("gestion_red", "router"), _CRUD)),
        ("Redes Ipv4", _g(("gestion_red", "ipv4"), _CRUD + [("escanear", "Escanear red")])),
        ("Monitoreo", _g(("gestion_red", "monitoreo"), _CRUD + [("antena", "Ver antena"), ("ping", "Ping Antena"), ("grafico", "Gráficos")])),
        ("Tráfico", _g(("gestion_red", "trafico"), [("lista", "Lista tráfico"), ("lista_visitadas", "Lista Ips visitadas")])),
        ("InventaOLT", _g(("gestion_red", "inventaolt"), [("menu", M), ("registrar", "Registrar / vincular ONU"), ("ajustes", "Ajustes y catálogos")])),
        ("Cajas Nap", _g(("gestion_red", "nap"), _CRUD)),
        ("Monitor BlackList", _g(("gestion_red", "blacklist"), [("menu", M), ("editar", "Agregar bloques y revisar")])),
        ("Trapemn", _g(("gestion_red", "trapemn"), [("menu", M), ("nuevo", "Nuevo Equipo"), ("plan", "Nuevo Plan")])),
    ]),
    ("Servicios", [
        ("Internet", _g(("servicios", "internet"), _CRUD)),
        ("Voz", _g(("servicios", "voz"), _CRUD)),
        ("Personalizado", _g(("servicios", "personalizado"), _CRUD)),
    ]),
    ("Clientes", [
        ("Usuarios", _g(("clientes", "usuarios"), [("menu", M), ("nuevo", N), ("eliminar", E), ("editar", "Ver perfil(Editar)"),
                                                   ("editarsave", "Editar datos"), ("activar", "Activar/Suspender"), ("retirar", "Retirar"),
                                                   ("herramientas", "Herramientas"), ("buscador", "Buscador General")])),
        ("Contratos", _g(("clientes", "contratos"), _CRUD)),
        ("Servicios", _g(("clientes", "servicios"), [("nuevo-servicio", N), ("eliminar-servicio", E), ("editar-servicio", D)])),
        ("Facturación", _g(("clientes", "facturacion"), [
            ("nuevo-factura", "Nueva factura"), ("eliminar-factura", "Eliminar factura"), ("editar-factura", "Editar factura"),
            ("null-factura", "Anular factura"), ("configuracion-factura", "Configuración"), ("pagar-factura", "Pagar factura"),
            ("editar-pago-factura", "Editar pago factura"), ("eliminar-pago-factura", "Eliminar pago factura"),
            ("agregar-saldo", "Agregar saldo"), ("eliminar-saldo", "Eliminar saldo")])),
        ("Soporte", _g(("clientes", "soporte"), [("nuevo-soporte", N), ("eliminar-soporte", E), ("editar-soporte", D), ("cerrar-soporte", "Cerrar")])),
        ("Email & SMS", _g(("clientes", "email"), [("nuevo-correo", "Nuevo correo"), ("reenviar-correo", "Reenviar correo"),
                                                    ("nuevo-sms", "Nuevo sms"), ("reenviar-sms", "Reenviar sms")])),
        ("Documentos", _g(("clientes", "contrato"), [("nuevo", "Nuevo Contrato"), ("eliminar", "Eliminar Contrato"), ("editar", "Editar Contrato")])
         + _g(("clientes", "doc"), [("nuevo-documento", "Nuevo documento"), ("eliminar-documento", "Eliminar documento"),
                                    ("editar-documento", "Editar documento"), ("nuevo-nota", "Nueva nota"), ("eliminar-nota", "Eliminar nota")])),
        ("Mapa clientes", [(("clientes", "mapa"), "Mapa cliente")]),
        ("Anuncios", _g(("clientes", "anuncios"), [("menu", M), ("nuevo-anuncio", N), ("eliminar-anuncio", E)])),
        ("Instalaciones", _g(("clientes", "instalaciones"), [
            ("menu", M), ("nuevo-instalacion", "Nuevo registro"), ("eliminar-registro-instalacion", "Eliminar registro"),
            ("editar-registro-instalacion", "Editar registro"), ("aceptar-instalacion", "Aceptar instalación"),
            ("eliminar-instalacion", "Eliminar instalación"), ("materiales-instalacion", "Agregar materiales"),
            ("alta-instalacion", "Dar alta instalación"), ("editar-instalacion", "Editar instalación")])),
        ("Correo", _g(("clientes", "correo"), [("menu", M), ("nuevo-correo-masivo", N), ("reenviar-correo-masivo", "Reenviar")])),
    ]),
    ("Corporativo", [
        ("Clientes corporativos", _g(("corporativo", "clientes"), [("menu", "Ver el panel y la pestaña Corporativo de la ficha"),
                                                                    ("editar", "Marcar corporativos, editar sus datos y contactos")])),
        ("Documentos", _g(("corporativo", "documentos"), [("ver", "Ver documentos y sus archivos"), ("editar", "Registrar, editar, subir archivos, renovar y anular"),
                                                          ("eliminar", "Eliminar documentos")])),
        ("Empresas del grupo", _g(("corporativo", "empresas"), [("ver", "Ver datos y cuentas bancarias"), ("editar", "Editar datos, logo y cuentas bancarias")])),
    ]),
    ("Fichas Hotspot", [
        ("Fichas", _g(("fichas-hotspot", "fichas"), [("menu", M), ("nuevo", N), ("eliminar", E), ("imprimir", "Imprimir")])),
        ("Router/Perfiles", _g(("fichas-hotspot", "router"), [
            ("menu", M), ("nuevo-router", "Nuevo router"), ("eliminar-router", "Eliminar router"), ("editar-router", "Editar router"),
            ("nuevo-perfil", "Nuevo perfil"), ("eliminar-perfil", "Eliminar perfil"), ("editar-perfil", "Editar perfil")])),
        ("Plantillas", _g(("fichas-hotspot", "plantillas"), _CRUD)),
    ]),
    ("Tareas", [("Lista tareas", _g(("tareas",), [("nuevo", N), ("eliminar", E), ("editar", D)]))]),
    ("Finanzas", [
        ("Facturas", _g(("finanzas", "facturas"), [("menu", M), ("pagar", "Pagar"), ("editar", D), ("eliminar", E),
                                                    ("anular", "Anular"), ("herramientas", "Herramientas")])),
        ("Registrar pago", [(("finanzas", "registrar-pago", "menu"), M), (("finanzas", "registrar-pago-masivo", "menu"), "Pagos masivos")]
         + _g(("finanzas", "registrar-pago"), [("pagar", "Pagar"), ("promesa", "Promesa de pago"), ("saldos", "Permitir saldos"),
                                               ("dia", "Cambiar dia de pago"), ("eliminar", "Eliminar pago"), ("editar", "Editar pago")])),
        ("Transacciones", _g(("finanzas", "transacciones"), [("menu", M), ("editar", D), ("eliminar", E),
                                                              ("resumen", "Resumen PDF/Totales"), ("estadisticas", "Estadísticas")])),
        ("Ingresos & Egresos", _g(("finanzas", "ingresos"), [("nuevo", N), ("eliminar", E), ("editar", D)])),
        ("Reporte pago", _g(("finanzas", "reporte"), [("marcar", "Marcar revisado"), ("pagar", "Pagar factura")])),
    ]),
    ("Almacén", [
        ("Categorías", _g(("almacen", "categorias"), [("menu", M), ("nuevo", N), ("editar", D), ("eliminar", E)])),
        ("Productos", _g(("almacen", "productos"), [("menu", M), ("nuevo", N), ("editar", D), ("eliminar", E)])),
        ("Trabajos realizados (solo lectura)", _g(("almacen", "trabajos"), [("menu", "Ver instalaciones y órdenes cerradas con materiales y fotos")])),
    ]),
    ("Ticket soporte", [("Ticket", _g(("soporte",), [("menu", M), ("nuevo", N), ("editar", D), ("eliminar", E), ("cerrar", "Cerrar")])
                         + [(("soporte", "remove", "respuestas"), "Eliminar Respuestas y Notas"),
                            (("soporte", "listar"), "Ver Todos los tickets (Solo para técnicos)")])]),
    ("SMS", [("SMS", _g(("sms",), [("menu", M), ("nuevo", N), ("reenviar", "Reenviar")]))]),
    ("Módulos", [
        ("Pagos BCP · Validar cobros", _g(("modulos", "bcp"), [("menu", M), ("subir", "Importar archivos TXT"), ("procesar", "Procesar / enviar pagos"),
                                                               ("editar", "Editar registros"), ("eliminar", "Eliminar lotes")])),
        ("Pagos BCP · Generar CREP", _g(("modulos", "bcp"), [("crep", "Consultar y generar CREP"), ("ajustes", "Ajustes BCP")])),
        ("API", _g(("modulos", "api"), [("menu", "Ver documentación de la API")])),
    ]),
    ("ERP", [
        # Agrupado igual que el menú ERP. Las filas «#…» son títulos de grupo (sin permisos).
        ("#Administración", []),
        ("Administración ERP", _g(("crm", "campo"), [("admin", "Administrador ERP: ve todas las ventas y arma la organización (jefes de ventas, supervisores)")])),
        ("Personal", _g(("crm", "personal"), [("menu", M), ("nuevo", N), ("editar", D), ("eliminar", E), ("brevete", "Ver brevetes (PDF)"),
                                              ("exportar", "Exportar a Excel"), ("tipos", "Gestionar tipos de personal"),
                                              ("pago", "Ver y editar cuenta de pago (banco, cuenta, CCI)"),
                                              ("importar", "Importar trabajadores desde Excel"),
                                              ("accesos", "Crear y vincular usuarios del sistema para el personal")])),
        ("Recursos humanos", _g(("crm", "rrhh"), [("menu", "Panel de RRHH: ve y edita a todo el personal y su asistencia"),
                                                  ("ausencias", "Registrar vacaciones, permisos, descansos médicos y licencias")])),
        ("Documentos de empresa (RUC)", _g(("crm", "rrhh_docs"), [("ver", "Ver el tablero de documentos mensuales (SCTR, Osiptel, MTC…) y abrirlos"),
                                                                  ("subir", "Subir documentos"), ("eliminar", "Eliminar documentos"),
                                                                  ("ajustes", "Registrar empresas (RUC), su régimen y los tipos de documento")])),
        ("Boletas del personal", _g(("crm", "boletas"), [("ver", "Ver boletas, vacaciones, CTS, gratificaciones y adelantos de cada trabajador"),
                                                         ("subir", "Subir boletas firmadas y registrar en qué empresa estuvo cada trabajador"),
                                                         ("eliminar", "Eliminar boletas")])),
        ("Equipos y cuadrillas", _g(("crm", "equipos"), [("menu", M), ("editar", "Crear y editar equipos y cuadrillas")])),
        ("Zonas", _g(("crm", "zonas"), [("menu", M), ("editar", "Crear y editar zonas")])),
        ("Ruta semanal", _g(("crm", "rutas"), [("menu", M), ("editar", "Armar la ruta de la semana")])),
        ("Asistencia", _g(("crm", "asistencia"), [("menu", M), ("marcar", "Marcar asistencia")])),
        ("Pagos al personal", _g(("crm", "planilla"), [("menu", M), ("editar", "Remuneración en la ficha, generar y editar quincena / fin de mes"),
                                                       ("adelantos", "Registrar y anular adelantos"), ("pagos", "Registrar pagos individuales y marcar pagado"),
                                                       ("archivo", "Generar archivo Telecrédito"), ("ajustes", "Ajustes (cuenta de cargo)"),
                                                       ("montos", "Ver montos y sueldos (sin esto genera, registra y cierra pero no ve cifras)")])),
        ("Comisiones", _g(("crm", "comisiones"), [("config", "Configurar comisiones por plan (Configuración ERP), sin Venta administrativa"),
                                                  ("config_admin", "Ver y configurar también la columna Venta administrativa"),
                                                  ("ver", "Ver reporte de comisiones (solo lo suyo y su equipo)"),
                                                  ("todas", "Ver las comisiones de todos y filtrar por rol"),
                                                  ("gestion", "Registrar gestión comercial: cambio de plan y recuperación de clientes")])),
        ("Proformas", _g(("crm", "proformas"), [("crear", "Hacer proformas y ver las suyas (quien la hace es el responsable de la venta)"),
                                                ("todas", "Ver y editar las proformas de todos")])),
        ("KPI clientes", _g(("crm", "kpi"), [("menu", M), ("exportar", "Exportar a Excel")])),
        ("Rendimiento de vendedores", _g(("crm", "rendimiento"), [("menu", "Ver rendimiento y analizar a su equipo (admin: a todos)"), ("exportar", "Exportar a Excel")])),
        ("Reportes", _g(("crm", "reportes"), [("menu", "Ver reportes (suspendidos y retirados, cobranza del mes)"), ("exportar", "Exportar a Excel")])),
        ("Finanzas internas", _g(("crm", "tesoreria"), [("menu", "Ver préstamos, proveedores, pagos fijos y agenda de pagos (montos de la empresa)"),
                                                        ("editar", "Registrar y editar préstamos, deudas con proveedores y pagos fijos"),
                                                        ("pagar", "Marcar cuotas y pagos como pagados")])),
        ("#Coordinación", []),
        ("Coordinación", _g(("crm", "campo"), [("validar", "Validar preventas (pasan a la bandeja del operador)"),
                                               ("asignar", "Asignar técnico y horario, reprogramar, en curso e instalada"),
                                               ("anular", "Anular ventas"),
                                               ("ordenes", "Órdenes de trabajo: crear averías, mantenimientos y planta, y asignarlas")])),
        ("#Ventas", []),
        ("Ventas de campo", _g(("crm", "campo"), [("vendedor", "Vendedor: registrar preventas y ver las suyas"),
                                                  ("supervisor", "Supervisor: ver y registrar las ventas de su equipo"),
                                                  ("jefatura", "Ventas (jefatura): ver todas, metas, aviso por Telegram")])),
        ("Reportes de ventas", _g(("crm", "ventas"), [("menu", M), ("exportar", "Exportar a Excel")])),
        ("#Técnicos", []),
        ("Técnico", _g(("crm", "campo"), [("tecnico", "Técnico: su agenda, iniciar, datos del servicio y confirmar instalada")])),
        ("#Planta", []),
        ("Jefatura de planta", _g(("crm", "campo"), [("planta", "Jefatura de planta: sus técnicos, sus funciones y sus metas")])),
        ("#Almacén", []),
    ] + _carros()),
    ("Ajustes", [
        ("Ajustes", _g(("ajustes",), [("menu", M), ("general", "General"), ("gestion", "Gestión de personal"), ("correo", "Servidor de correo"),
                                      ("facturacion", "Facturación"), ("facturaelectronica", "Factura Electrónica"), ("pasarela", "Pasarelas de pago"),
                                      ("plantillas", "Editor plantillas"), ("portal", "Portal cliente"), ("soporte", "Tickets"),
                                      ("importar", "Importar clientes"), ("ubicaciones", "Ubicaciones"), ("exportar", "Exportar Tablas")])),
        ("Ajustes", _g(("ajustes",), [("sms", "SMS"), ("cloud", "Cloud"), ("google", "Google"), ("base-datos", "Base de datos"),
                                      ("cambiomasivo", "Cambios masivos"), ("predeterminada", "Plantillla configuración"), ("crontab", "Crontab"),
                                      ("log", "Logs"), ("sistema", "Sistema"), ("servidor", "Servidor"), ("licencia", "Licencia"),
                                      ("migrar", "Migrar"), ("actualizar", "Actualizar sistema")])),
    ]),
    ("Widget Inicio", [
        ("Widgets", _g(("widget",), [("online", "Clientes Online"), ("transacciones", "Transacciones"), ("facturas", "Facturas"),
                                     ("soporte", "Ticket soporte"), ("trafico", "Tráfico"), ("resumen", "Resumen sistema")])),
        ("Widgets", _g(("widget",), [("pagos", "Pagos registrados"), ("conectados", "Últimos Conectados"), ("servidor", "Servidor"),
                                     ("resumen_facturacion", "Resumen Facturación"), ("emisores", "Emisores")])),
    ]),
    ("Widget Notificaciones", [
        ("Widgets", _g(("widget-not",), [("telegram", "Telegram"), ("pago", "Registrar Pago"), ("general", "Notificaciones generales"),
                                         ("soporte", "Notificaciones Soporte")])),
    ]),
]


def campo(ruta) -> str:
    return "p:" + "/".join(ruta)


def _leer(d, ruta):
    for k in ruta:
        if not isinstance(d, dict):
            return ""
        d = d.get(k, "")
    return d


def vista(acceso: str):
    """Secciones con el estado de cada interruptor, para la plantilla."""
    d = phpser.loads(acceso or "") or {}
    out = []
    for titulo, cols in SECCIONES:
        cs, act, tot = [], 0, 0
        for ct, items in cols:
            its = []
            for ruta, et in items:
                from .acceso import tiene
                on = tiene(d, "/".join(ruta))  # incluye los permisos nuevos heredados
                act += on; tot += 1
                its.append({"campo": campo(ruta), "etiqueta": et, "on": on})
            cs.append({"titulo": ct, "permisos": its})
        out.append({"titulo": titulo, "columnas": cs, "activos": act, "total": tot})
    return out


def guardar(acceso_actual: str, form) -> str:
    """Aplica los interruptores del formulario sobre el acceso actual (conserva llaves desconocidas)."""
    d = phpser.loads(acceso_actual or "") or {}
    if not isinstance(d, dict):
        d = {}
    for _, cols in SECCIONES:
        for _, items in cols:
            for ruta, _ in items:
                cur = d
                for k in ruta[:-1]:
                    if not isinstance(cur.get(k), dict):
                        cur[k] = {}
                    cur = cur[k]
                cur[ruta[-1]] = "1" if form.get(campo(ruta)) else ""
    return phpser.dumps(d)
