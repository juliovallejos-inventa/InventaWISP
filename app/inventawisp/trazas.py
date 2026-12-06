"""Trazabilidad de cambios, como MikroWISP: el log guarda en logsistema.data_cambios un JSON {"anterior": {...}, "nuevos": {...}}
(las claves con <b>…</b> y valor null son títulos de sección) y «ver cambios» lo muestra como tabla Campo / Valor anterior / Valor actual."""
import html
import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import text

from .db import engine, fila, filas
from .seguridad import marca

r = APIRouter()

ACTIVADO = {True: "Activado", False: "Desactivado"}


def _op(lista, v, defecto=None):
    v = "" if v is None else str(v)
    return dict(lista).get(v, defecto if defecto is not None else v)


def _imp(otros: str) -> list[str]:
    from . import phpser
    try:
        d = phpser.loads(otros or "") or {}
    except Exception:  # noqa: BLE001
        d = {}
    return [str(d.get(i, d.get(str(i), "0")) or "0") for i in (1, 2, 3)]


def _auto(data: str):
    from . import phpser
    try:
        a = str((phpser.loads(data or "") or {}).get("auto", ""))
    except Exception:  # noqa: BLE001
        a = ""
    return {"0": "Desactivado", "1": "Al Crear factura de servicio", "2": "Al Registrar pago"}.get(a)


def config_cliente(a: dict) -> dict:
    """Foto de la configuración de facturación y notificaciones de un cliente (fila de tblavisouser), con los mismos rótulos
    que usa MikroWISP en su trazabilidad."""
    from .clientes import AVISOS, DIAS_ANTES, GRACIA, IMPUESTO, MESES_CORTE, RECORDATORIO
    corte_fijo = str(a.get("fecha_corte_fija") or "")
    i1, i2, i3 = _imp(a.get("otros_impuestos"))
    return {
        "<b>Facturación</b>": None,
        "tipo": _op([("0", "Prepago (Adelantado)"), ("1", "Postpago (Vencido)")], a.get("tipopago")),
        "Dia Pago": str(a.get("diapago") or ""),
        "Crear Factura": _op(DIAS_ANTES, a.get("diafactura")),
        "Tipo impuesto": _op(IMPUESTO, a.get("impuesto")),
        "Días de gracia": _op(GRACIA, a.get("corteautomatico")),
        "Aplicar Corte": _op(MESES_CORTE, a.get("meses")),
        "Bajar Velocidad": "Activado" if str(a.get("limit_velocidad") or "0") == "1" else "Desactivado",
        "Corte fijo Programado": corte_fijo if corte_fijo and not corte_fijo.startswith("0000") else "Desactivado",
        "Aplicar Mora": ACTIVADO[str(a.get("mora") or "") == "on"],
        "Aplicar Reconexión": ACTIVADO[str(a.get("reconexion") or "") == "on"],
        "impuesto #1 (%)": i1, "impuesto #2 (%)": i2, "impuesto #3 (%)": i3,
        "<b>Notificaciones</b>": None,
        "Aviso Nueva Factura": _op(AVISOS, a.get("tipoaviso")),
        "Aviso En Pantalla": _op(DIAS_ANTES, a.get("avisopantalla")),
        "Recordatorios de Pago": _op(AVISOS, a.get("tiporecordatorio")),
        "Recordatorio #1": _op(RECORDATORIO, a.get("avisosms")),
        "Recordatorio #2": _op(RECORDATORIO, a.get("avisosms2")),
        "Recordatorio #3": _op(RECORDATORIO, a.get("avisosms3")),
        "<b>Facturación Electronica</b>": None,
        "Emitir Factura": "Activado" if str(a.get("invoice_electronic") or "0") == "1" else "Desactivado",
        "Emision automatica": _auto(a.get("invoice_data")),
    }


def configs(where: str = "1=1", **p) -> dict:
    """{cliente: foto} de los clientes que cumplan el filtro (alias a = tblavisouser, u = usuarios)."""
    return {int(x["cliente"]): config_cliente(x) for x in
            filas(f"SELECT a.* FROM tblavisouser a JOIN usuarios u ON u.id=a.cliente WHERE {where}", **p)}


def datos(anterior: dict, nuevos: dict) -> str:
    return json.dumps({"anterior": anterior, "nuevos": nuevos}, ensure_ascii=True)


def registrar(cliente: int, operador: int, texto: str, anterior: dict, nuevos: dict) -> None:
    with engine.begin() as c:
        c.execute(text("INSERT INTO logsistema (log, operador, idcliente, tipolog, data_cambios) VALUES (:l, :o, :c, 0, :d)"),
                  {"l": marca(texto).encode("latin-1", "replace").decode("latin-1"), "o": operador, "c": cliente or 0, "d": datos(anterior, nuevos)})


def registrar_varios(regs: list[tuple], operador: int, texto: str) -> int:
    """regs = [(cliente, anterior, nuevos)]; un registro por cliente (como el cambio masivo de MikroWISP)."""
    if not regs:
        return 0
    with engine.begin() as c:
        c.execute(text("INSERT INTO logsistema (log, operador, idcliente, tipolog, data_cambios) VALUES (:l, :o, :c, 0, :d)"),
                  [{"l": marca(texto), "o": operador, "c": cid, "d": datos(a, n)} for cid, a, n in regs])
    return len(regs)


def filas_tabla(data: str) -> list[dict]:
    """Filas para la tabla «Trazabilidad de Cambios» (sirve también para los logs que dejó MikroWISP)."""
    try:
        d = json.loads(data or "")
    except (ValueError, TypeError):
        return []
    if not isinstance(d, dict):
        return []
    ant, nue = d.get("anterior") or {}, d.get("nuevos") or {}
    if not isinstance(ant, dict) or not isinstance(nue, dict):
        return []
    out = []
    for k in list(dict.fromkeys(list(ant) + list(nue))):
        a, n = ant.get(k), nue.get(k)
        if a is None and n is None and k.startswith("<b>"):  # título de sección
            out.append({"seccion": True, "campo": html.unescape(k.replace("<b>", "").replace("</b>", ""))})
            continue
        sa = "" if a is None else str(a)
        sn = "" if n is None else str(n)
        out.append({"seccion": False, "campo": k[:1].upper() + k[1:], "anterior": sa, "nuevo": sn, "cambio": sa != sn})
    return out


@r.get("/logs/{lid:int}/cambios")
def ver_cambios(request: Request, lid: int):
    from .main import pagina
    x = fila("SELECT l.id, l.log, l.idcliente, l.data_cambios, l.fechalog, u.nombre cliente FROM logsistema l "
             "LEFT JOIN usuarios u ON u.id=l.idcliente WHERE l.id=:i", i=lid)
    if not x:
        return HTMLResponse("No encontrado", status_code=404)
    return pagina(request, "log_cambios.html", x=x, filas=filas_tabla(x["data_cambios"]))
