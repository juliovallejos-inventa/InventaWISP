"""Portal del cliente (como /cliente de MikroWISP): login con Nº de usuario, email o cédula + contraseña
(usuarios.codigo). Sesión propia (cookie iw_cliente), separada de la de los operadores.

Dos temas (Ajustes › Portal cliente › Tema): «moderno» (azul marino como los recibos modernos, con menú lateral en PC,
riel de íconos en tablet y barra inferior en el celular) y «espacial» (el morado anterior, solo resumen).
Las secciones siguen los interruptores de Ajustes › Portal cliente (Mis comprobantes, Informar pago, Soporte técnico…).
"""
import os
import re
import time
from datetime import date, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import crud
from .db import fila, filas, valor

r = APIRouter()
COOKIE = "iw_cliente"
_firma = URLSafeTimedSerializer(os.environ.get("APP_SECRET", "dev-inseguro"), salt="portal-cliente")
_intentos: dict[str, list[float]] = {}
DEFECTO = {"portal_comprobantes": "on", "portal_documentos": "on", "portal_reporte": "on", "portal_notificaciones": "on",
           "portal_autologin": "on", "portal_widget_trafico": "on", "portal_tema": "moderno"}


def opciones() -> dict:
    o = dict(DEFECTO)
    o.update({x["clave"]: x["valor"] for x in filas("SELECT clave, valor FROM iw_ajustes WHERE clave LIKE 'portal\\_%'")})
    o.update({x["setting"]: x["value"] for x in filas("SELECT setting, value FROM tblconfiguration WHERE setting IN "
                                                      "('titulo_portal','urltest','pestana','html_personalizado')")})
    return o


def _cliente(request: Request):
    try:
        cid = _firma.loads(request.cookies.get(COOKIE) or "", max_age=7 * 86400)
    except BadSignature:
        return None
    return fila("SELECT id, nombre, cedula, estado, correo, movil, telefono, direccion_principal FROM usuarios WHERE id=:i", i=int(cid))


def _moderno(o) -> bool:
    return (o.get("portal_tema") or "moderno") != "espacial"


def _pagina(request, nombre, **ctx):
    from .diseno import ajustes as datos_empresa
    from .main import plantillas
    a = datos_empresa()
    emp = {"nombre_empresa": a.get("nombre_empresa"), "direccion_empresa": a.get("direccion_empresa"), "telefono_empresa": a.get("telefono_empresa")}
    o = ctx.pop("o", None) or opciones()
    return plantillas.TemplateResponse(request, nombre, {"emp": emp, "a": a, "o": o, "ok": request.query_params.get("ok", ""),
                                                         "error_q": request.query_params.get("error", ""), **ctx})


def _ir(url, ok="", error=""):
    q = ("?ok=" + quote(ok)) if ok else (("?error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


# ---------------------------------------------------------------- ingreso
@r.get("/clientes/login", response_class=HTMLResponse)
@r.get("/portal/login", response_class=HTMLResponse)
def login_form(request: Request, error: str = ""):
    o = opciones()
    return _pagina(request, "portal_login_m.html" if _moderno(o) else "portal_login.html", error=error, o=o)


@r.post("/clientes/login")
@r.post("/portal/login")
def login(request: Request, usuario: str = Form(...), clave: str = Form(...), recordar: str = Form("")):
    o = opciones()
    plantilla = "portal_login_m.html" if _moderno(o) else "portal_login.html"
    ip = request.client.host if request.client else "?"
    ahora = time.time()
    _intentos[ip] = [t for t in _intentos.get(ip, []) if ahora - t < 600]
    if len(_intentos[ip]) >= 8:
        return _pagina(request, plantilla, o=o, error="Demasiados intentos. Espera unos minutos e inténtalo de nuevo.")
    u = (usuario or "").strip()
    c = fila("SELECT id, codigo, estado FROM usuarios WHERE (id=:i OR (correo<>'' AND correo=:u) OR (cedula<>'' AND cedula=:u)) "
             "AND estado<>'RETIRADO' ORDER BY id LIMIT 1", i=int(u) if u.isdigit() else -1, u=u)
    if not c or not c["codigo"] or c["codigo"] != clave:
        _intentos[ip].append(ahora)
        return _pagina(request, plantilla, o=o, error="Datos de acceso incorrectos")
    resp = RedirectResponse("/portal", status_code=303)
    resp.set_cookie(COOKIE, _firma.dumps(int(c["id"])), httponly=True, secure=True, samesite="lax",
                    max_age=7 * 86400 if recordar else None)
    return resp


@r.get("/portal/salir")
def salir():
    resp = RedirectResponse("/clientes/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


@r.get("/clientes/{cid:int}/portal")
def vista_previa(request: Request, cid: int):
    """Desde el panel (Herramientas › Portal cliente): abre el portal como ese cliente, sin pedir su contraseña.
    Solo operadores con sesión (la ruta no es pública); queda en el log del cliente."""
    op = getattr(request.state, "op", None)
    if not op or not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
        return RedirectResponse("/clientes", status_code=303)
    crud.log(cid, int(op["id"]), "Vista previa del portal del cliente desde el panel")
    resp = RedirectResponse("/portal", status_code=303)
    resp.set_cookie(COOKIE, _firma.dumps(cid), httponly=True, secure=True, samesite="lax")
    return resp


# ---------------------------------------------------------------- datos comunes
def _resumen(cid: int) -> dict:
    facturas = filas("SELECT id, legal, emitido, vencimiento, total, estado, pago, forma, cobrado FROM facturas WHERE idcliente=:c "
                     "AND estado<>'anulado' ORDER BY id DESC LIMIT 60", c=cid)
    pendientes = [f for f in facturas if f["estado"] == "No pagado"]
    deuda = sum(float(f["total"] or 0) - float(f["cobrado"] or 0) for f in pendientes)
    servicios = filas("SELECT s.id, p.plan, p.velocidad, s.costo, s.ip, s.direccion, s.instalado, s.status_user, sv.nodo FROM tblservicios s "
                      "LEFT JOIN perfiles p ON p.id=s.idperfil LEFT JOIN server sv ON sv.id=s.nodo WHERE s.idcliente=:c", c=cid)
    cobro = fila("SELECT diapago, corteautomatico FROM tblavisouser WHERE cliente=:c", c=cid) or {}
    prox = min((f["vencimiento"] for f in pendientes if isinstance(f["vencimiento"], date)), default=None)
    corte = prox + timedelta(days=int(cobro.get("corteautomatico") or 0)) if prox else None
    hist = list(reversed([f for f in facturas if f["estado"] in ("pagado", "No pagado")][:6]))
    maxh = max([float(h["total"] or 0) for h in hist] + [1])
    meses = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
    for h in hist:
        v = h["vencimiento"] if isinstance(h["vencimiento"], date) else date.today()
        m = v.replace(day=1) - timedelta(days=1)
        h["mes"], h["alto"] = meses[m.month - 1], max(8, round(float(h["total"] or 0) * 100 / maxh))
    return {"facturas": facturas, "pendientes": pendientes, "deuda": deuda, "servicios": servicios, "diapago": cobro.get("diapago"),
            "prox": prox, "corte": corte, "hist": hist}


def _con_cliente(request: Request):
    c = _cliente(request)
    return (c, None) if c else (None, RedirectResponse("/clientes/login", status_code=303))


def _vista(request, seccion, c, **ctx):
    o = opciones()
    if not _moderno(o):  # el tema espacial solo tiene la página de resumen
        d = _resumen(int(c["id"]))
        tickets = filas("SELECT id, asunto, fecha_soporte, estado FROM soporte WHERE idcliente=:c ORDER BY id DESC LIMIT 10", c=c["id"])
        return _pagina(request, "portal.html", o=o, c=c, tickets=tickets, **d)
    n_tickets = valor("SELECT COUNT(*) FROM soporte WHERE idcliente=:c AND estado<>'cerrado'", c=c["id"]) or 0
    return _pagina(request, "portal_m.html", o=o, c=c, seccion=seccion, n_tickets=n_tickets, hoy=date.today(),
                   hoy_iso=date.today().isoformat(), **ctx)


# ---------------------------------------------------------------- secciones
@r.get("/portal", response_class=HTMLResponse)
def inicio(request: Request):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    return _vista(request, "inicio", c, **_resumen(int(c["id"])))


@r.get("/portal/comprobantes", response_class=HTMLResponse)
def comprobantes(request: Request, estado: str = ""):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    d = _resumen(int(c["id"]))
    if estado == "pendientes":
        d["facturas"] = d["pendientes"]
    elif estado == "pagados":
        d["facturas"] = [f for f in d["facturas"] if f["estado"] == "pagado"]
    return _vista(request, "comprobantes", c, filtro=estado, **d)


@r.get("/portal/servicios", response_class=HTMLResponse)
def servicios(request: Request):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    return _vista(request, "servicios", c, **_resumen(int(c["id"])))


@r.get("/portal/factura/{fid:int}")
def factura(request: Request, fid: int):
    c = _cliente(request)
    if not c:
        return RedirectResponse("/clientes/login", status_code=303)
    if not valor("SELECT COUNT(*) FROM facturas WHERE id=:f AND idcliente=:c", f=fid, c=int(c["id"])):
        return _ir("/portal/comprobantes", error="Comprobante no encontrado")
    from .diseno import recibo
    return recibo(request, fid)


# ---- Informar pago (tabla reporte; los campos salen de campos_personalizados como en MikroWISP)
def _campos_reporte():
    return filas("SELECT nombre, descripcion, requerido, name_mysql FROM campos_personalizados ORDER BY orden")


@r.get("/portal/informar-pago", response_class=HTMLResponse)
def informar(request: Request):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    d = _resumen(int(c["id"]))
    reportes = filas("SELECT id, asunto, fecha, total, transaccion, estado, fecha2 FROM reporte WHERE idcliente=:c ORDER BY id DESC LIMIT 20",
                     c=c["id"])
    return _vista(request, "informar", c, campos=_campos_reporte(), reportes=reportes, pendientes=d["pendientes"],
                  formas=[x["pasarela"] for x in filas("SELECT pasarela FROM pasarelaotros ORDER BY id")])


@r.post("/portal/informar-pago")
async def informar_guardar(request: Request):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    f = await request.form()
    datos = {"idcliente": int(c["id"]), "fecha2": datetime.now()}
    for campo in _campos_reporte():
        k = campo["name_mysql"]
        if k == "adjunto":
            up = f.get("adjunto")
            ruta = ""
            if up is not None and getattr(up, "filename", ""):
                contenido = await up.read()
                if len(contenido) > 5 * 1048576:
                    return _ir("/portal/informar-pago", error="El adjunto supera 5 MB")
                ext = os.path.splitext(up.filename)[1].lower()
                if ext not in (".jpg", ".jpeg", ".png", ".pdf", ".webp"):
                    return _ir("/portal/informar-pago", error="El adjunto debe ser una imagen o PDF")
                os.makedirs("/archivos/reportes", exist_ok=True)
                ruta = f"reportes/{int(c['id'])}_{int(time.time())}{ext}"
                with open(f"/archivos/{ruta}", "wb") as fh:
                    fh.write(contenido)
            if campo["requerido"] == "on" and not ruta:
                return _ir("/portal/informar-pago", error="Adjunta la foto o PDF del voucher")
            datos["adjunto"] = ruta
            continue
        v = (f.get(k) or "").strip()
        if campo["requerido"] == "on" and not v:
            return _ir("/portal/informar-pago", error=f"Completa «{campo['nombre']}»")
        if k == "total":
            try:
                v = f"{float(v.replace(',', '.')):.2f}"
            except ValueError:
                return _ir("/portal/informar-pago", error="El total pagado no es válido")
        if k == "nfactura":
            v = int(v) if v.isdigit() and valor("SELECT COUNT(*) FROM facturas WHERE id=:f AND idcliente=:c", f=int(v), c=c["id"]) else 0
        datos[k] = v
    datos.setdefault("asunto", "Reporte de pago")
    crud.guardar("reporte", "id", 0, crud.completar("reporte", datos))
    crud.log(int(c["id"]), 0, f"Reporte de pago desde el portal: S/ {datos.get('total', '')} · Op. {datos.get('transaccion', '')}")
    return _ir("/portal/informar-pago", ok="¡Gracias! Recibimos tu reporte de pago; lo validaremos pronto.")


# ---- Soporte técnico (tablas soporte + ticket)
@r.get("/portal/soporte", response_class=HTMLResponse)
def soporte(request: Request, t: int = 0):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    tickets = filas("SELECT s.id, s.asunto, s.fecha_soporte, s.estado, s.lastdate, d.dp, d.color FROM soporte s "
                    "LEFT JOIN departamentos d ON d.id=s.dp WHERE s.idcliente=:c ORDER BY s.id DESC LIMIT 30", c=c["id"])
    abierto, msgs = None, []
    if t:
        abierto = next((x for x in tickets if int(x["id"]) == t), None)
        if abierto:
            import html as _h
            msgs = filas("SELECT t.id, t.fecha_hora, t.contenido, t.state, t.nota, COALESCE(NULLIF(l.nombre,''), 'Soporte') tecnico "
                         "FROM ticket t LEFT JOIN login l ON l.id=t.idtecnico WHERE t.idticket=:i AND t.nota=0 ORDER BY t.id", i=t)
            for m in msgs:
                m["contenido"] = _h.unescape(m["contenido"] or "")
    dps = filas("SELECT id, dp FROM departamentos WHERE portal='on' ORDER BY id") or filas("SELECT id, dp FROM departamentos ORDER BY id")
    return _vista(request, "soporte", c, tickets=tickets, abierto=abierto, msgs=msgs, dps=dps)


@r.post("/portal/soporte")
async def soporte_nuevo(request: Request):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    f = await request.form()
    asunto, texto = (f.get("asunto") or "").strip()[:150], (f.get("mensaje") or "").strip()
    if not asunto or not texto:
        return _ir("/portal/soporte", error="Escribe el asunto y el detalle de tu consulta")
    ahora = datetime.now()
    tid = crud.guardar("soporte", "id", 0, crud.completar("soporte", {
        "idcliente": int(c["id"]), "dp": int(f.get("dp") or 1), "asunto": asunto, "fecha_soporte": ahora, "estado": "abierto",
        "solicitante": (c["nombre"] or "")[:250], "lastdate": ahora, "operador": "portal", "procede": "portal"}))
    crud.guardar("ticket", "id", 0, crud.completar("ticket", {"idticket": tid, "contenido": _limpio(texto), "fecha_hora": ahora,
                                                             "idtecnico": 0, "state": 0, "nota": 0}))
    crud.log(int(c["id"]), 0, f"Nuevo ticket de soporte desde el portal #{tid}")
    return RedirectResponse(f"/portal/soporte?t={tid}&ok=" + quote("Ticket creado. Te responderemos pronto."), status_code=303)


@r.post("/portal/soporte/{tid:int}")
async def soporte_responder(request: Request, tid: int):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    s = fila("SELECT id, estado FROM soporte WHERE id=:i AND idcliente=:c", i=tid, c=c["id"])
    if not s:
        return _ir("/portal/soporte", error="Ticket no encontrado")
    texto = ((await request.form()).get("mensaje") or "").strip()
    if texto:
        ahora = datetime.now()
        crud.guardar("ticket", "id", 0, crud.completar("ticket", {"idticket": tid, "contenido": _limpio(texto), "fecha_hora": ahora,
                                                                 "idtecnico": 0, "state": 0, "nota": 0}))
        crud.guardar("soporte", "id", tid, {"lastdate": ahora, "estado": "abierto" if s["estado"] == "cerrado" else s["estado"]})
    return RedirectResponse(f"/portal/soporte?t={tid}", status_code=303)


def _limpio(t: str) -> str:
    import html as _h
    return _h.escape(t).replace("\n", "<br>")


# ---- Mi cuenta (cambiar contraseña / actualizar datos, según Ajustes › Portal cliente)
@r.get("/portal/cuenta", response_class=HTMLResponse)
def cuenta(request: Request):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    return _vista(request, "cuenta", c)


@r.post("/portal/cuenta/clave")
async def cuenta_clave(request: Request):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    if opciones().get("portal_password") != "on":
        return _ir("/portal/cuenta", error="El cambio de contraseña no está habilitado")
    f = await request.form()
    actual, nueva, rep = f.get("actual") or "", f.get("nueva") or "", f.get("repite") or ""
    if valor("SELECT codigo FROM usuarios WHERE id=:i", i=c["id"]) != actual:
        return _ir("/portal/cuenta", error="La contraseña actual no es correcta")
    if len(nueva) < 6 or nueva != rep:
        return _ir("/portal/cuenta", error="La nueva contraseña debe tener 6 caracteres o más y coincidir")
    crud.guardar("usuarios", "id", int(c["id"]), {"codigo": nueva})
    crud.log(int(c["id"]), 0, "El cliente cambió su contraseña desde el portal")
    return _ir("/portal/cuenta", ok="Contraseña actualizada")


@r.post("/portal/cuenta/datos")
async def cuenta_datos(request: Request):
    c, ir = _con_cliente(request)
    if ir:
        return ir
    if opciones().get("portal_datos") != "on":
        return _ir("/portal/cuenta", error="La actualización de datos no está habilitada")
    f = await request.form()
    correo = (f.get("correo") or "").strip()
    if correo and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", correo):
        return _ir("/portal/cuenta", error="El correo no es válido")
    datos = {"correo": correo[:120], "movil": (f.get("movil") or "").strip()[:30], "telefono": (f.get("telefono") or "").strip()[:30]}
    crud.guardar("usuarios", "id", int(c["id"]), datos)
    crud.log(int(c["id"]), 0, "El cliente actualizó sus datos de contacto desde el portal")
    return _ir("/portal/cuenta", ok="Datos actualizados")
