"""Menú lateral: mismas secciones y nombres que el panel actual de MikroWISP.
Las rutas en None aún no existen en Inventa ISP y se muestran atenuadas."""
MENU = [
    ("Inicio", "fa-solid fa-house", "/", None),
    ("ERP", "fa-solid fa-chart-pie", None, [
        ("Mi trabajo", "#grupo"), ("Mi agenda", "/erp/tecnico"), ("Mi stock", "/almacen/mi-stock"), ("Mi panel de ventas", "/erp/vendedor"), ("Mi rendimiento", "/erp/rendimiento/yo"),
        ("Ventas", "#grupo"), ("Jefatura de ventas", "/erp/jefatura"), ("Supervisión", "/erp/supervisor"), ("Metas y resultados", "/erp/metas"),
        ("Reportes de ventas", "/erp/ventas"), ("Comisiones", "/erp/comisiones"), ("Seguimiento últimos 3 meses", "/erp/seguimiento"),
        ("Operaciones de campo", "#grupo"), ("Órdenes de trabajo", "/erp/ordenes"), ("Solicitudes del técnico", "/erp/solicitudes"),
        ("Jefatura de planta", "/erp/planta"), ("Bandeja de planta", "/erp/planta/bandeja"),
        ("Recojo de equipos", "/erp/recojos"),
        ("Recursos humanos", "#grupo"), ("Panel de RRHH", "/erp/rrhh"), ("Personal", "/erp/personal"), ("Documentos de empresa", "/erp/rrhh/documentos"), ("Boletas", "/erp/rrhh/boletas"), ("Empresas (RUC)", "/erp/rrhh/empresas"), ("Equipos y asistencia", "/erp/equipos"), ("Pagos al personal", "/erp/pagos"),
        ("Equivalencias de vendedor", "/erp/vendedores"),
        ("Finanzas internas", "#grupo"), ("Agenda de pagos", "/erp/finanzas"), ("Préstamos bancarios", "/erp/finanzas/prestamos"),
        ("Proveedores por pagar", "/erp/finanzas/proveedores"), ("Pagos fijos", "/erp/finanzas/fijos"), ("Préstamos al personal", "/erp/pagos/adelantos"),
        ("Flota", "#grupo"), ("Carros", "/carros"),
        ("Indicadores y ajustes", "#grupo"), ("Reportes", "/erp/reportes/bajas"), ("KPI clientes", "/erp/kpi"), ("Rendimiento de vendedores", "/erp/rendimiento"), ("Alertas por rol", "/erp/alertas/roles"), ("Configuración ERP", "/erp/organizacion"), ("Configurar comisiones", "/erp/comisiones/config")]),
    ("Corporativo", "fa-solid fa-building", None, [("Clientes corporativos", "/corporativo"), ("Proformas", "/erp/proformas"), ("Documentos", "/corporativo/documentos"), ("Plantilla de contrato", "/corporativo/plantillas"),
        ("Empresas del grupo", "/corporativo/empresas")]),
    ("Gestión de Red", "fa-solid fa-laptop", None, [("Routers", "/red/routers"), ("InventaOLT", "/red/smartolt"), ("Redes IPv4", "/red/ipv4"),
        ("Monitoreo", "/red/monitoreo"), ("Cajas Nap", "/red/nap"), ("Tráfico", "/red/trafico"),
        ("Ips Visitadas", None), ("Monitor BlackList", "/red/blacklist")]),
    ("Servicios", "fa-solid fa-star", None, [("Internet", "/planes"), ("Voz", "/planes/voz"), ("Personalizado", "/planes/otros")]),
    ("Clientes", "fa-solid fa-users", None, [("Usuarios", "/clientes"), ("Mapa clientes", "/mapa"), ("Anuncios", "/anuncios"),
        ("Instalaciones", "/instalaciones"), ("Contratos", "/contratos"), ("Correos", "/correos")]),
    ("Tareas", "fa-regular fa-calendar-days", "/tareas", None),
    ("Finanzas", "fa-solid fa-hand-holding-dollar", None, [("Facturas", "/facturas"), ("Registrar pago", "/pagos/nuevo"),
        ("Registrar pagos Masivos", "/finanzas/pagos-masivos"), ("Transacciones", "/transacciones"), ("Otros Ingresos & Egresos", "/finanzas/ingresos-egresos"),
        ("Reportes de pago (Portal cliente)", "/finanzas/reportes-pago"), ("Facturación Electrónica", "/sunat"), ("Estadísticas", "/finanzas/estadisticas")]),
    ("Almacén", "fa-solid fa-cubes", None, [("Paso a paso", "#grupo"), ("1. Almacenes", "/almacen/almacenes"), ("2. Proveedores", "/almacen/proveedores"), ("3. Catálogo y carretes", "/almacen/catalogo"), ("4. Conteo de inventario", "/almacen/conteos"), ("5. Kardex y stock", "/almacen/kardex"), ("Buscar serie", "/almacen/serie"), ("Trabajos realizados", "/almacen/trabajos"), ("Recojos por validar", "/erp/recojos"), ("Sistema anterior", "#grupo"), ("Tipos de Productos", "/almacen/tipos"), ("Productos", "/almacen")]),
    ("Tickets", "fa-regular fa-life-ring", None, [("Esperando respuesta", "/tickets?action=open"), ("Contestados", "/tickets?action=answered"), ("Cerrados", "/tickets?action=close")]),
    ("Mensajeria", "fa-regular fa-comments", None, [("Envío masivo", "/mensajeria/masivo"), ("Mensajes enviados", "/mensajeria/enviados"), ("Mensajes recibidos", "/mensajeria/recibidos")]),
    ("Módulos", "fa-solid fa-puzzle-piece", None, [("Pagos BCP", "/bcp"), ("API", "/modulos/api")]),
    ("Ajustes", "fa-solid fa-gears", "/ajustes", None),
]


def marcar(ruta: str, query: str = ""):
    """Devuelve el menú con el ítem activo según la ruta actual."""
    out = []
    for nombre, icono, url, subs in MENU:
        if subs:
            def coincide(u):
                if not u:
                    return False
                if "?" in u:
                    base, q = u.split("?", 1)
                    return ruta == base and (q in query or (not query and u == subs_q0.get(base)))
                if u.startswith("#"):  # título de grupo dentro del submenú
                    return False
                return ruta == u or ruta.startswith(u + "/") or (u != "/" and ruta.startswith(u))
            subs_q0 = {}
            for _, u0 in subs:
                if u0 and "?" in u0:
                    subs_q0.setdefault(u0.split("?")[0], u0)
            mejor = max((len(u) for _, u in subs if coincide(u)), default=0)
            items = [(n, u, coincide(u) and len(u) == mejor) for n, u in subs]
            out.append({"nombre": nombre, "icono": icono, "subs": items, "activo": any(a for _, _, a in items)})
        else:
            out.append({"nombre": nombre, "icono": icono, "url": url, "subs": None,
                        "activo": url is not None and (ruta == url or (url != "/" and ruta.startswith(url))
                                                       or (url == "/ajustes" and ruta.startswith("/mensajeria/configuracion")))})  # vive en Ajustes (Julio 21/12)
    return out


def filtrar(menu: list, op) -> list:
    """Quita del menú lo que los permisos del usuario no le abren, los subtítulos que quedan vacíos y las secciones sin nada."""
    from . import acceso
    if not op or acceso.es_libre(op):
        return [({**m, "subs": _avisos(m["subs"])} if m.get("subs") else m) for m in menu]
    ve = lambda u: acceso.puede(op, "GET", u.split("?")[0])  # noqa: E731
    out = []
    for m in menu:
        if not m.get("subs"):
            if not m.get("url") or m["url"] == "/" or ve(m["url"]):
                out.append(m)
            continue
        subs, pend = [], None
        for n, u, a in m["subs"]:
            if u and u.startswith("#"):
                pend = (n, u, a)
            elif u and ve(u):
                if pend:
                    subs.append(pend)
                    pend = None
                subs.append((n, u, a))
        if subs:
            out.append({**m, "subs": _avisos(subs)})
    return out


def _avisos(subs: list) -> list:
    """Agenda de pagos con el número de pagos vencidos y por vencer."""
    if not any(u == "/erp/finanzas" for _, u, _a in subs):
        return subs
    from . import tesoreria
    al = tesoreria.alertas()
    n = al["vencidos"] + al["pronto"]
    return [((f"{nm} ⚠ {n}" if n else nm) if u == "/erp/finanzas" else nm, u, a) for nm, u, a in subs]
