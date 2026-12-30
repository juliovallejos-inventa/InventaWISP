"""Barra «← Volver · Inicio / Sección / Pantalla / Detalle» de TODAS las pantallas (Julio 21/12).
La pone base.html sola a partir de la dirección y del menú, así una pantalla nueva ya nace con ella.
Estándar (Julio 21/12): Volver a la izquierda y la ruta a la derecha. En Ajustes los pasos los da ajustes.navegacion."""
import re
from functools import lru_cache

from starlette.routing import Match

SIN_BARRA = {"/"}

# direcciones que no cuelgan de la opción del menú a la que pertenecen (se usa la primera que el usuario pueda abrir)
_ALIAS = [
    ("/erp/campo", ["/erp/jefatura", "/erp/supervisor", "/erp/vendedor", "/erp/ordenes"]),
    ("/erp/reportes", ["/erp/reportes/bajas"]),
    ("/erp/recojo", ["/erp/recojos"]),
    ("/almacen/a-cargo", ["/almacen/kardex"]),
    ("/almacen/consumo", ["/almacen/trabajos"]),
    ("/corporativo/cliente", ["/corporativo"]),
    ("/corporativo/contratos", ["/corporativo/documentos"]),
    ("/corporativo/actas", ["/corporativo/documentos"]),
]
# nombre de las pantallas intermedias (las que quedan entre la opción del menú y la pantalla actual)
_NOMBRES = [
    (r"/clientes/(\d+)", "Cliente Nº {}"), (r"/facturas/(\d+)", "Factura Nº {}"), (r"/tickets/(\d+)", "Ticket Nº {}"),
    (r"/erp/proformas/(\d+)", "Proforma"), (r"/corporativo/contratos/(\d+)", "Contrato"), (r"/corporativo/actas/(\d+)", "Acta"), (r"/red/routers/(\d+)", "Router"), (r"/carros/vehiculos/(\d+)", "Vehículo"),
    (r"/carros/vehiculos", "Vehículos"), (r"/erp/rrhh/trabajador/(\d+)", "Trabajador"), (r"/erp/campo/(\d+)", "Venta Nº {}"),
    (r"/almacen/conteos/(\d+)", "Conteo"), (r"/almacen/catalogo/(\d+)", "Producto"), (r"/almacen/almacenes/(\d+)", "Almacén"),
    (r"/erp/alertas", "Mis alertas"), (r"/erp/pagos/ajustes", "Cuenta de la empresa"),
]


def _dentro(ruta: str, base: str) -> bool:
    return ruta == base or ruta.startswith(base + "/")


def _raices() -> list:
    """[(url, nombre, sección)] de cada opción del menú."""
    from .menu import MENU
    out, vistas = [], set()
    for sec, _i, url, subs in MENU:
        for n, u in ([(sec, url)] if url else []) + list(subs or []):
            if not u or not u.startswith("/") or u == "/":
                continue
            if "?" in u:  # Tickets: una sola pantalla con tres filtros
                n, u = sec, u.split("?")[0]
            if u not in vistas:
                vistas.add(u)
                out.append((u, re.sub(r"^\d+\. ", "", n), "" if n == sec else sec))
    return out


@lru_cache(maxsize=2048)
def _existe(app, ruta: str) -> bool:
    for r in app.routes:
        if "GET" in (getattr(r, "methods", None) or ()) and r.matches({"type": "http", "method": "GET", "path": ruta, "root_path": ""})[0] == Match.FULL:
            return True
    return False


def _nombre(ruta: str) -> str:
    for pat, n in _NOMBRES:
        m = re.fullmatch(pat, ruta)
        if m:
            return n.format(*(str(int(g)) for g in m.groups()))
    ult = ruta.rsplit("/", 1)[-1]
    return "" if ult.isdigit() else ult.replace("-", " ").capitalize()


def barra(request, ctx: dict) -> dict | None:
    """{pasos: [(texto, url)], atras, actual}: actual='' significa que base.html pone el título de la pantalla."""
    from . import acceso
    op = getattr(request.state, "op", None)
    ruta = request.url.path.rstrip("/") or "/"
    if not op or ruta in SIN_BARRA or request.query_params.get("modal") == "1":
        return None
    ve = lambda u: acceso.puede(op, "GET", u)  # noqa: E731
    raices = _raices()
    raiz, base = None, ""
    for a, destinos in _ALIAS:
        if _dentro(ruta, a) and ruta not in destinos:
            u = next((d for d in destinos if ve(d)), destinos[0])
            raiz, base = next((x for x in raices if x[0] == u), None), a
            break
    if not raiz:
        raiz = max((x for x in raices if _dentro(ruta, x[0])), key=lambda x: len(x[0]), default=None)
        base = raiz[0] if raiz else ""
    pasos = [("Inicio", "/")]
    if raiz:
        if raiz[2]:
            pasos.append((raiz[2], ""))
        if ruta == raiz[0]:
            return {"pasos": pasos, "atras": "/", "actual": raiz[1]}
        pasos.append((raiz[1], raiz[0] if ve(raiz[0]) else ""))
    partes = ruta.split("/")
    for i in range(2, len(partes)):
        p = "/".join(partes[:i])
        if len(p) > len(base) and p != (raiz or ("",))[0] and _existe(request.app, p) and ve(p):
            if _nombre(p):  # sin nombre propio (formularios de edición): se omite y se vuelve a la lista
                pasos.append((_nombre(p), p))
    return {"pasos": pasos, "atras": next((u for _, u in reversed(pasos) if u), "/"), "actual": "",
            "titulo": str(ctx.get("titulo") or "") or _nombre(ruta) or "Detalle"}
