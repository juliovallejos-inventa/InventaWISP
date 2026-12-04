"""Ajustes › Facturación automática: modo, ejecuciones y comparación con MikroWISP."""
import html
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import automatico as au
from .db import engine

r = APIRouter()
MODOS = [("apagado", "Apagado"), ("simulacion", "Simulación (calcula y compara, no escribe)"), ("activo", "Activo (crea facturas y suspende)")]


def _ir(url, ok="", error=""):
    q = ("ok=" + quote(ok)) if ok else ("error=" + quote(error) if error else "")
    return RedirectResponse(url + (("&" if "?" in url else "?") + q if q else ""), status_code=303)


@r.get("/ajustes/facturacion-automatica")
def ver(request: Request, e: int = 0):
    from .main import pagina
    det = au.detalle(e) if e else None
    comp = au.comparar(e) if det and det["tarea"] == "factura" else None
    return pagina(request, "automatico.html", modo=au.modo(), modos=MODOS, mk=au.ajuste("auto_corte_mikrotik") == "on", ambos=au.ajuste("aviso_factura_ambos") == "on",
                  horas={t: au._hora(t) for t in au.TAREAS}, tareas=au.TAREAS, hist=au.historial(), det=det, comp=comp,
                  hoy=date.today().isoformat(), ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""))


@r.post("/ajustes/facturacion-automatica")
async def guardar(request: Request):
    f = await request.form()
    m = f.get("modo") if f.get("modo") in dict(MODOS) else "apagado"
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('auto_modo', :m)"), {"m": m})
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('auto_corte_mikrotik', :v)"), {"v": "on" if f.get("mk") else ""})
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('aviso_factura_ambos', :v)"), {"v": "on" if f.get("ambos") else ""})
    from . import crud
    op = request.state.op
    crud.log(0, int(op["id"]), f"Facturación automática: modo {m}, corte en MikroTik {'SI' if f.get('mk') else 'NO'}, aviso de factura por correo y SMS {'SI' if f.get('ambos') else 'NO'}")
    return _ir("/ajustes/facturacion-automatica", ok="Cambios guardados")


@r.post("/ajustes/facturacion-automatica/ejecutar")
async def ejecutar(request: Request):
    f = await request.form()
    tarea = f.get("tarea") if f.get("tarea") in au.TAREAS else "factura"
    m = "activo" if f.get("modo") == "activo" else "simulacion"
    try:
        fecha = date.fromisoformat(f.get("fecha") or "")
    except ValueError:
        return _ir("/ajustes/facturacion-automatica", error="Fecha no válida")
    if m == "activo" and fecha != date.today():
        return _ir("/ajustes/facturacion-automatica", error="En modo activo solo se puede ejecutar la fecha de hoy")
    op = request.state.op
    res = au.ejecutar(tarea, fecha, m, por=op.get("usuario") or "admin")
    if res.get("omitido") or res.get("error"):
        return _ir("/ajustes/facturacion-automatica", error=html.escape(res.get("omitido") or res.get("error")))
    return _ir("/ajustes/facturacion-automatica", ok=f"{au.TAREAS[tarea][1]} ({'simulación' if m != 'activo' else 'activo'}) del "
               f"{fecha:%d/%m/%Y}: {res.get('cantidad', 0)} registro(s)")


@r.post("/ajustes/facturacion-automatica/{eid:int}/eliminar")
def eliminar(eid: int):
    """Solo se borran registros de simulación (para volver a simular ese día)."""
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_auto_ejecuciones WHERE id=:i AND modo='simulacion'"), {"i": eid})
    return _ir("/ajustes/facturacion-automatica", ok="Simulación eliminada")
