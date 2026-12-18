"""Mi cuenta, cambio de contraseña y notificaciones del encabezado (igual que MikroWISP).

Notificaciones: tabla noticenter. tipo 0 = router desconectado, 4 = router conectado (campana),
tipo 1 con portal=0 = "Nuevo ticket designado" (contador = las de tickets aún abiertos).
"""
from datetime import datetime

import bcrypt
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

from . import seguridad
from .db import engine, fila, filas

r = APIRouter()


def _op(request) -> int:
    return int(request.state.op["id"])


def _hace(f) -> str:
    if not f:
        return ""
    s = int((datetime.now() - f).total_seconds())
    if s < 60:
        return "Hace un momento"
    if s < 3600:
        n = s // 60; return f"Hace {n} minuto{'s' if n > 1 else ''}"
    if s < 86400:
        n = s // 3600; return f"Hace {n} Hora{'s' if n > 1 else ''}"
    n = s // 86400
    return f"Hace {n} día{'s' if n > 1 else ''}"


@r.get("/notificaciones.json")
def notificaciones():
    gen = filas("SELECT id, tipo, titulo, detalle, fecha FROM noticenter WHERE tipo IN (0,4) ORDER BY id DESC LIMIT 50")
    n_gen = len(gen)
    sop = filas("SELECT n.id, n.titulo, n.detalle, n.fecha, n.idsoporte FROM noticenter n JOIN soporte s ON s.id=n.idsoporte "
                "WHERE n.tipo=1 AND n.portal=0 AND s.estado='abierto' ORDER BY n.id DESC LIMIT 10")
    n_sop = fila("SELECT COUNT(*) n FROM noticenter n JOIN soporte s ON s.id=n.idsoporte "
                 "WHERE n.tipo=1 AND n.portal=0 AND s.estado='abierto'")["n"]
    return JSONResponse({
        "general": {"total": n_gen, "items": [{"titulo": " ".join((x["titulo"] or "").split()), "detalle": x["detalle"],
                                               "conectado": int(x["tipo"]) == 4, "hace": _hace(x["fecha"])} for x in gen]},
        "soporte": {"total": int(n_sop), "items": [{"titulo": x["titulo"], "detalle": x["detalle"], "hace": _hace(x["fecha"]),
                                                    "url": f"/tickets/{int(x['idsoporte'])}"} for x in sop]}})


@r.post("/notificaciones/eliminar")
def notificaciones_eliminar():
    with engine.begin() as c:
        c.execute(text("DELETE FROM noticenter WHERE tipo IN (0,4)"))
    return JSONResponse({"ok": True})


@r.get("/mi-cuenta")
def mi_cuenta(request: Request):
    from .main import pagina
    v = fila("SELECT id, nombre, username, correo, movil, fb, twitter, privilege, timeout FROM login WHERE id=:i", i=_op(request))
    roles = {0: "Administrador", 1: "Pagos", 2: "Soporte técnico", 3: "Vendedor"}
    return pagina(request, "mi_cuenta.html", v=v, rol=roles.get(int(v["privilege"] or 0), ""),
                  tab=request.query_params.get("tab", "datos"), ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""))


@r.post("/mi-cuenta")
async def mi_cuenta_guardar(request: Request):
    f = await request.form()
    d = {k: (f.get(k) or "").strip() for k in ("nombre", "correo", "movil", "fb", "twitter")}
    if not d["nombre"]:
        return RedirectResponse("/mi-cuenta?error=El%20nombre%20es%20obligatorio", status_code=303)
    with engine.begin() as c:
        c.execute(text("UPDATE login SET nombre=:nombre, correo=:correo, movil=:movil, fb=:fb, twitter=:twitter WHERE id=:i"),
                  {**d, "i": _op(request)})
    resp = RedirectResponse("/mi-cuenta?ok=Datos%20actualizados", status_code=303)
    op = dict(request.state.op, nombre=d["nombre"])
    resp.set_cookie(seguridad.COOKIE, seguridad.crear_cookie(op), httponly=True, samesite="lax", max_age=seguridad.DURACION)
    return resp


@r.post("/mi-cuenta/config")
async def mi_cuenta_config(request: Request):
    f = await request.form()
    try:
        t = max(0, int(f.get("timeout") or 0))
    except ValueError:
        t = 0
    with engine.begin() as c:
        c.execute(text("UPDATE login SET timeout=:t WHERE id=:i"), {"t": t, "i": _op(request)})
    return RedirectResponse("/mi-cuenta?tab=config&ok=Cambios%20guardados", status_code=303)


@r.get("/mi-cuenta/timeout.json")
def mi_timeout(request: Request):
    return JSONResponse({"timeout": int(fila("SELECT timeout FROM login WHERE id=:i", i=_op(request))["timeout"] or 0)})


@r.post("/mi-cuenta/clave")
async def cambiar_clave(request: Request):
    f = await request.form()
    antigua, nueva = f.get("antigua") or "", f.get("nueva") or ""
    if len(nueva) < 6:
        return JSONResponse({"ok": False, "msg": "La nueva contraseña debe tener al menos 6 caracteres"})
    if not seguridad.autenticar(request.state.op["usuario"], antigua):
        return JSONResponse({"ok": False, "msg": "La contraseña antigua no es correcta"})
    if nueva != (f.get("repite") or nueva):
        return JSONResponse({"ok": False, "msg": "Las contraseñas no coinciden"})
    dni = str(fila("SELECT COALESCE((SELECT dni FROM iw_crm_personal WHERE operador_id=:i LIMIT 1), '') d", i=_op(request))["d"] or "")
    if nueva == antigua or (dni and nueva == dni):
        return JSONResponse({"ok": False, "msg": "Usa una contraseña distinta a tu DNI y a la anterior"})
    h = bcrypt.hashpw(nueva.encode(), bcrypt.gensalt()).decode()
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_operador_clave (login_id, hash) VALUES (:i, :h)"), {"i": _op(request), "h": h})
        c.execute(text("UPDATE iw_erp_acceso SET cambiar_clave=0 WHERE login_id=:i"), {"i": _op(request)})
    from . import accesos
    accesos.olvidar(_op(request))
    return JSONResponse({"ok": True, "msg": "Contraseña actualizada"})
