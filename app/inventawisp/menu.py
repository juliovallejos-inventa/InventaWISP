"""Menú lateral: mismas secciones y nombres que el panel actual de MikroWISP.
Las rutas en None aún no existen en InventaWISP y se muestran atenuadas."""
MENU = [
    ("Inicio", "fa-solid fa-house", "/", None),
    ("Gestión de Red", "fa-solid fa-laptop", None, [("Routers", "/red/routers"), ("SMARTOLT", "/red/smartolt"), ("Redes IPv4", "/red/ipv4"),
        ("Monitoreo", "/red/monitoreo"), ("Cajas Nap", "/red/nap"), ("Tráfico", "/red/trafico"),
        ("Ips Visitadas", None), ("Monitor BlackList", None)]),
    ("Servicios", "fa-solid fa-star", None, [("Internet", "/planes"), ("Voz", "/planes/voz"), ("Personalizado", "/planes/otros")]),
    ("Clientes", "fa-solid fa-users", None, [("Usuarios", "/clientes"), ("Mapa clientes", "/mapa"), ("Anuncios", "/anuncios"),
        ("Instalaciones", "/instalaciones"), ("Contratos", "/contratos"), ("Correos", "/correos")]),
    ("Tareas", "fa-regular fa-calendar-days", "/tareas", None),
    ("Finanzas", "fa-solid fa-hand-holding-dollar", None, [("Facturas", "/facturas"), ("Registrar pago", "/pagos/nuevo"),
        ("Registrar pagos Masivos", "/finanzas/pagos-masivos"), ("Transacciones", "/transacciones"), ("Otros Ingresos & Egresos", "/finanzas/ingresos-egresos"),
        ("Reportes de pago (Portal cliente)", "/finanzas/reportes-pago"), ("Facturación Electrónica", "/sunat"), ("Estadísticas", "/finanzas/estadisticas")]),
    ("Almacén", "fa-solid fa-cubes", None, [("Tipos de Productos", None), ("Proveedores", None), ("Productos", None)]),
    ("Tickets", "fa-regular fa-life-ring", None, [("Esperando respuesta", None), ("Contestados", None), ("Cerrados", None)]),
    ("Mensajeria", "fa-regular fa-comments", None, [("Mensajes enviados", None), ("Mensajes recibidos", None)]),
    ("Módulos", "fa-solid fa-puzzle-piece", None, [("Recaudación BCP", "/bcp"),
        ("Ciclo de facturación (simulación)", "/ciclo")]),
    ("Ajustes", "fa-solid fa-gears", "/ajustes", None),
]


def marcar(ruta: str):
    """Devuelve el menú con el ítem activo según la ruta actual."""
    out = []
    for nombre, icono, url, subs in MENU:
        if subs:
            def coincide(u):
                return bool(u) and (ruta == u or ruta.startswith(u + "/") or (u != "/" and ruta.startswith(u)))
            mejor = max((len(u) for _, u in subs if coincide(u)), default=0)
            items = [(n, u, coincide(u) and len(u) == mejor) for n, u in subs]
            out.append({"nombre": nombre, "icono": icono, "subs": items, "activo": any(a for _, _, a in items)})
        else:
            out.append({"nombre": nombre, "icono": icono, "url": url, "subs": None,
                        "activo": url is not None and (ruta == url or (url != "/" and ruta.startswith(url)))})
    return out
