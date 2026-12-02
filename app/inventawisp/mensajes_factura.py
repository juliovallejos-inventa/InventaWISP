"""Mensajes en factura (Ajustes › Mensajes Facturas), como MikroWISP: textos que salen en el PDF de facturas/recibos
mediante la variable {mensaje_personalizado}, hasta la fecha «Activa hasta», para todos o un grupo de clientes."""
from datetime import date

from .db import filas, valor


def opciones_filtro():
    ops = [("todos", "Todos los clientes"), ("ACTIVO", "Clientes activos"), ("SUSPENDIDO", "Clientes suspendidos")]
    ops += [(f"router:{x['id']}", f"Router: {x['nodo']}") for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    ops += [(f"zona:{x['id']}", f"Ubicación: {x['zona']}") for x in filas("SELECT id, zona FROM zonas ORDER BY id")]
    return ops


def _cond(filtro: str):
    f = filtro or "todos"
    if f in ("ACTIVO", "SUSPENDIDO"):
        return "u.estado=:v", f
    if f.startswith("router:"):
        return "EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.nodo=:v)", f.split(":", 1)[1]
    if f.startswith("zona:"):
        return "EXISTS (SELECT 1 FROM tblavisouser a WHERE a.cliente=u.id AND a.zona=:v)", f.split(":", 1)[1]
    return "u.estado<>'RETIRADO'", ""


def contar(filtro: str) -> int:
    cond, v = _cond(filtro)
    return int(valor(f"SELECT COUNT(*) FROM usuarios u WHERE {cond}", v=v) or 0)


def para_cliente(cid: int) -> str:
    """Mensajes vigentes que aplican al cliente (uno por línea)."""
    textos = []
    for m in filas("SELECT mensaje, filtro FROM notificaciones_factura WHERE vencimiento >= :h ORDER BY id", h=date.today()):
        cond, v = _cond(m["filtro"])
        if valor(f"SELECT COUNT(*) FROM usuarios u WHERE u.id=:c AND {cond}", c=cid, v=v):
            textos.append(m["mensaje"] or "")
    return "<br>".join(t for t in textos if t)
