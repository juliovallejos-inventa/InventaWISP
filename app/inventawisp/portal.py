"""Portal del cliente (como /cliente de MikroWISP): login con Nº de usuario, email o cédula + contraseña
(usuarios.codigo), y una página con su resumen, servicios, comprobantes y tickets.
Sesión propia (cookie iw_cliente), separada de la de los operadores."""
import os
import time
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .db import fila, filas, valor

r = APIRouter()
COOKIE = "iw_cliente"
_firma = URLSafeTimedSerializer(os.environ.get("APP_SECRET", "dev-inseguro"), salt="portal-cliente")
_intentos: dict[str, list[float]] = {}


def _cliente(request: Request):
    try:
        cid = _firma.loads(request.cookies.get(COOKIE) or "", max_age=7 * 86400)
    except BadSignature:
        return None
    return fila("SELECT id, nombre, cedula, estado, correo, movil, direccion_principal FROM usuarios WHERE id=:i", i=int(cid))


def _pagina(request, nombre, **ctx):
    from .main import plantillas
    emp = {x["setting"]: x["value"] for x in filas("SELECT setting, value FROM tblconfiguration WHERE setting IN "
                                                    "('nombre_empresa','direccion_empresa','telefono_empresa')")}
    return plantillas.TemplateResponse(request, nombre, {"emp": emp, **ctx})


@r.get("/portal/login", response_class=HTMLResponse)
def login_form(request: Request, error: str = ""):
    return _pagina(request, "portal_login.html", error=error)


@r.post("/portal/login")
def login(request: Request, usuario: str = Form(...), clave: str = Form(...), recordar: str = Form("")):
    ip = request.client.host if request.client else "?"
    ahora = time.time()
    _intentos[ip] = [t for t in _intentos.get(ip, []) if ahora - t < 600]
    if len(_intentos[ip]) >= 8:
        return _pagina(request, "portal_login.html", error="Demasiados intentos. Espera unos minutos e inténtalo de nuevo.")
    u = (usuario or "").strip()
    c = fila("SELECT id, codigo, estado FROM usuarios WHERE (id=:i OR (correo<>'' AND correo=:u) OR (cedula<>'' AND cedula=:u)) "
             "AND estado<>'RETIRADO' ORDER BY id LIMIT 1", i=int(u) if u.isdigit() else -1, u=u)
    if not c or not c["codigo"] or c["codigo"] != clave:
        _intentos[ip].append(ahora)
        return _pagina(request, "portal_login.html", error="Datos de acceso incorrectos")
    resp = RedirectResponse("/portal", status_code=303)
    resp.set_cookie(COOKIE, _firma.dumps(int(c["id"])), httponly=True, samesite="lax",
                    max_age=7 * 86400 if recordar else None)
    return resp


@r.get("/portal/salir")
def salir():
    resp = RedirectResponse("/portal/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


@r.get("/portal", response_class=HTMLResponse)
def inicio(request: Request):
    c = _cliente(request)
    if not c:
        return RedirectResponse("/portal/login", status_code=303)
    cid = int(c["id"])
    facturas = filas("SELECT id, legal, emitido, vencimiento, total, estado, pago, forma FROM facturas WHERE idcliente=:c "
                     "AND estado<>'anulado' ORDER BY id DESC LIMIT 24", c=cid)
    deuda = sum(float(f["total"] or 0) for f in facturas if f["estado"] == "No pagado")
    pendientes = [f for f in facturas if f["estado"] == "No pagado"]
    servicios = filas("SELECT p.plan, p.velocidad, s.costo, s.ip, s.direccion, s.instalado FROM tblservicios s "
                      "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:c", c=cid)
    tickets = filas("SELECT id, asunto, fecha_soporte, estado FROM soporte WHERE idcliente=:c ORDER BY id DESC LIMIT 10", c=cid)
    cobro = fila("SELECT diapago FROM tblavisouser WHERE cliente=:c", c=cid) or {}
    return _pagina(request, "portal.html", c=c, facturas=facturas, deuda=deuda, pendientes=pendientes, servicios=servicios,
                   tickets=tickets, diapago=cobro.get("diapago"))


@r.get("/portal/factura/{fid:int}")
def factura(request: Request, fid: int):
    c = _cliente(request)
    if not c:
        return RedirectResponse("/portal/login", status_code=303)
    if not valor("SELECT COUNT(*) FROM facturas WHERE id=:f AND idcliente=:c", f=fid, c=int(c["id"])):
        return RedirectResponse("/portal?error=" + quote("Comprobante no encontrado"), status_code=303)
    from .plantillas import _imprimir
    return _imprimir("factura", fid)
