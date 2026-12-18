"""Menú lateral: mismas secciones y nombres que el panel actual de MikroWISP.
Las rutas en None aún no existen en Inventa ISP y se muestran atenuadas."""
MENU = [
    ("Inicio", "fa-solid fa-house", "/", None),
    ("Gestión de Red", "fa-solid fa-laptop", None, [("Routers", "/red/routers"), ("INVENTAOLT", "/red/smartolt"), ("Redes IPv4", "/red/ipv4"),
        ("Monitoreo", "/red/monitoreo"), ("Cajas Nap", "/red/nap"), ("Tráfico", "/red/trafico"),
        ("Ips Visitadas", None), ("Monitor BlackList", "/red/blacklist")]),
    ("Servicios", "fa-solid fa-star", None, [("Internet", "/planes"), ("Voz", "/planes/voz"), ("Personalizado", "/planes/otros")]),
    ("Clientes", "fa-solid fa-users", None, [("Usuarios", "/clientes"), ("Mapa clientes", "/mapa"), ("Anuncios", "/anuncios"),
        ("Instalaciones", "/instalaciones"), ("Contratos", "/contratos"), ("Correos", "/correos")]),
    ("ERP", "fa-solid fa-chart-pie", None, [
        ("Administración", "#grupo"), ("Administración ERP", "/erp/organizacion"), ("Personal", "/erp/personal"),
        ("Equipos y asistencia", "/erp/equipos"), ("Pagos al personal", "/erp/pagos"), ("KPI clientes", "/erp/kpi"), ("Equivalencias de vendedor", "/erp/vendedores"),
        ("Coordinación", "#grupo"), ("Órdenes de trabajo", "/erp/ordenes"), ("Solicitudes del técnico", "/erp/solicitudes"),
        ("Ventas", "#grupo"), ("Metas y resultados", "/erp/metas"), ("Ventas (jefatura)", "/erp/jefatura"), ("Supervisor", "/erp/supervisor"),
        ("Vendedor", "/erp/vendedor"), ("Reportes de ventas", "/erp/ventas"),
        ("Técnicos", "#grupo"), ("Técnico", "/erp/tecnico"), ("Mi stock", "/almacen/mi-stock"),
        ("Planta", "#grupo"), ("Jefatura de planta", "/erp/planta"), ("Bandeja de planta", "/erp/planta/bandeja"),
        ("Almacén", "#grupo"), ("Carros", "/carros")]),
    ("Tareas", "fa-regular fa-calendar-days", "/tareas", None),
    ("Finanzas", "fa-solid fa-hand-holding-dollar", None, [("Facturas", "/facturas"), ("Registrar pago", "/pagos/nuevo"),
        ("Registrar pagos Masivos", "/finanzas/pagos-masivos"), ("Transacciones", "/transacciones"), ("Otros Ingresos & Egresos", "/finanzas/ingresos-egresos"),
        ("Reportes de pago (Portal cliente)", "/finanzas/reportes-pago"), ("Facturación Electrónica", "/sunat"), ("Estadísticas", "/finanzas/estadisticas")]),
    ("Almacén", "fa-solid fa-cubes", None, [("Paso a paso", "#grupo"), ("1. Almacenes", "/almacen/almacenes"), ("2. Proveedores", "/almacen/proveedores"), ("3. Catálogo y carretes", "/almacen/catalogo"), ("4. Conteo de inventario", "/almacen/conteos"), ("5. Kardex y stock", "/almacen/kardex"), ("Sistema anterior", "#grupo"), ("Tipos de Productos", "/almacen/tipos"), ("Productos", "/almacen")]),
    ("Tickets", "fa-regular fa-life-ring", None, [("Esperando respuesta", "/tickets?action=open"), ("Contestados", "/tickets?action=answered"), ("Cerrados", "/tickets?action=close")]),
    ("Mensajeria", "fa-regular fa-comments", None, [("Mensajes enviados", "/mensajeria/enviados"), ("Mensajes recibidos", "/mensajeria/recibidos")]),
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
                        "activo": url is not None and (ruta == url or (url != "/" and ruta.startswith(url)))})
    return out
