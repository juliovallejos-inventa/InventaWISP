"""InventaWISP: aplicación web."""
import html as _html
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import seguridad
from . import acceso
from sqlalchemy import text
from .db import engine, fila, filas, valor

BASE = Path(__file__).parent
app = FastAPI(title="Inventa ISP", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
plantillas = Jinja2Templates(directory=BASE / "templates")



def soles(v) -> str:
    return "S/. {:,.2f}".format(float(v or 0))


def fecha(v) -> str:
    if not v or str(v).startswith("0000"):
        return ""
    return v.strftime("%d/%m/%Y") if hasattr(v, "strftime") else str(v)


plantillas.env.filters["soles"] = soles


def _phpdes(v):
    from . import phpser
    try:
        r = phpser.loads(v) if v else {}
        return r if isinstance(r, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


plantillas.env.filters["phpdes"] = _phpdes
plantillas.env.globals["timedelta"] = timedelta
# versión de los archivos estáticos (cambia sola al desplegar): el navegador los guarda en caché y los renueva solo cuando cambian
import hashlib as _hl
def _v_estatico(nombre):
    try:
        return _hl.md5((BASE / "static" / nombre).read_bytes()).hexdigest()[:8]
    except OSError:
        return "0"
plantillas.env.globals["v_base"] = _v_estatico("base.js")
plantillas.env.globals["v_refresco"] = _v_estatico("refresco.js")


def _cpe_de(fid) -> dict | None:
    """Comprobante SUNAT ya emitido para una factura: {numero: 'BI01-2', pdf, tipo}, o None."""
    import re as _r
    try:
        x = fila("SELECT tipodoc, data FROM factura_electronica_peru WHERE idfactura=:f AND estado_anulado='' ORDER BY id DESC LIMIT 1", f=int(fid))
    except Exception:  # noqa: BLE001
        return None
    if not x:
        return None
    d = x["data"] or ""
    m = _r.search(r's:5:"serie";s:\d+:"([^"]+)";s:6:"numero";i:(\d+)', d)
    p = _r.search(r's:14:"enlace_del_pdf";s:\d+:"([^"]+)"', d) or _r.search(r's:6:"enlace";s:\d+:"([^"]+)"', d)
    pdf = (p.group(1) + ("" if p.group(1).endswith(".pdf") else ".pdf")) if p else ""
    return {"numero": f"{m.group(1)}-{m.group(2)}" if m else "", "pdf": pdf, "tipo": "Factura" if int(x["tipodoc"] or 0) == 1 else "Boleta"}


plantillas.env.globals["cpe_de"] = _cpe_de
from .fotos import puede_editar as _foto_editar  # noqa: E402
plantillas.env.globals["foto_editar"] = _foto_editar
from .fotos import notas_de as _notas_de  # noqa: E402
plantillas.env.globals["notas_de"] = _notas_de


def _puede_ver(request, ruta: str) -> bool:
    """Para mostrar un enlace solo si quien mira puede abrirlo."""
    from . import acceso as _a
    op = getattr(getattr(request, "state", None), "op", None)
    return bool(op) and _a.puede(op, "GET", ruta)


plantillas.env.globals["puede_ver"] = _puede_ver
plantillas.env.filters["fecha"] = fecha
plantillas.env.filters["fromjson"] = lambda v: json.loads(v) if v else {}

PUBLICAS = ("/login", "/admin/login", "/clientes/login", "/static", "/salud", "/api/v1/", "/logo/", "/portal")
# Lo que se puede abrir en el dominio del portal (ej. clientes.empresa.pe): solo el portal del cliente.
DEL_PORTAL = ("/portal", "/clientes/login", "/static", "/salud", "/logo/", "/favicon")
_dominios: dict = {"t": 0.0, "admin": "", "portal": ""}


def dominios() -> tuple[str, str]:
    """Dominio del sistema (Ajustes › General › URL del sistema) y del portal (URL Portal cliente). Caché 60 s.
    Con una IP o «localhost» no se separa nada: así en la red local se entra por cualquiera de los dos."""
    import time as _t
    from urllib.parse import urlparse
    if _t.time() - _dominios["t"] > 60:
        try:
            a = valor("SELECT valor FROM iw_ajustes WHERE clave='sistema_url'") or ""
            p = valor("SELECT value FROM tblconfiguration WHERE setting='url_portal'") or ""
        except Exception:  # noqa: BLE001
            a = p = ""
        es_nombre = lambda h: bool(h) and not re.fullmatch(r"[\d.]+|localhost|\[[0-9a-f:]+\]", h)  # noqa: E731
        ha, hp = (urlparse(a).hostname or "").lower(), (urlparse(p).hostname or "").lower()
        _dominios.update(t=_t.time(), admin=ha if es_nombre(ha) else "", portal=hp if es_nombre(hp) else "", url_portal=p)
    return _dominios["admin"], _dominios["portal"]


@app.on_event("startup")
def _inicio() -> None:
    seguridad.preparar_tablas()
    from . import bcp, sunat
    bcp.preparar_tablas()
    sunat.preparar_tablas()
    from . import automatico, radius
    try:
        radius.preparar_tablas()
    except Exception:  # noqa: BLE001
        pass
    from . import blacklist
    blacklist.iniciar()  # revisión diaria de listas negras (Gestión de Red › Monitor BlackList)
    automatico.iniciar()  # reloj de la facturación automática (respeta el modo de Ajustes › Facturación automática)
    from . import respaldo as _resp
    from . import sms as _sms
    _sms.iniciar()  # cola de SMS (solo si está encendido «Enviar la cola automáticamente» en Ajustes › SMS)
    from . import notificar as _notif
    _notif.iniciar()  # WhatsApp (Chatwoot) y Telegram a clientes + recordatorios del día (Mensajeria › Configuración de mensajes)
    _resp.iniciar()  # monitoreo de routers cada minuto y respaldo diario (base + MikroTik) a Telegram
    from . import corporativo as _corp
    _corp.iniciar()  # una vez al día: aviso por correo de documentos corporativos que vencen a los 90, 60 y 30 días
    try:  # una vez: a jefes de ventas y coordinadores que ya existían se les suma lo corporativo y Proformas
        from . import accesos as _acc
        _acc.corporativo_roles()
        _acc.empresas_solo_admin()  # una vez: Empresas del grupo solo para administradores
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import proformas as _pf
        _pf.ligar_proformas_sin_cliente()  # una vez: proformas sin cliente quedan ligadas a uno (se crea si no existe)
        _pf.corporativos_de_proformas()  # una vez: clientes creados desde Proformas quedan como corporativos
    except Exception:  # noqa: BLE001
        pass
    sunat.iniciar_reloj_estados()  # cada 30 min: marca ACEPTADO los comprobantes que SUNAT ya aceptó


@app.middleware("http")
async def _sesion(request: Request, call_next):
    h_admin, h_portal = dominios()
    host = (request.headers.get("host") or "").split(":")[0].lower()
    ruta = request.url.path
    if h_portal and host == h_portal and h_portal != h_admin:  # dominio del portal: solo el portal, con su login adelante
        if not ruta.startswith(DEL_PORTAL):
            return RedirectResponse("/clientes/login", status_code=303)
    elif h_portal and h_admin and host == h_admin and ruta.startswith(("/portal", "/clientes/login")) and h_portal != h_admin:
        return RedirectResponse(f"https://{h_portal}/clientes/login", status_code=303)
    request.state.op = seguridad.leer_cookie(request.cookies.get(seguridad.COOKIE))
    if not request.state.op and not request.url.path.startswith(PUBLICAS):
        return RedirectResponse("/admin/login", status_code=303)
    op = request.state.op
    if op and not request.url.path.startswith(PUBLICAS):
        from . import acceso
        viendo = _ver_como(request)
        if viendo:
            seguridad.VIA_ADMIN.set(f"{op.get('usuario')}-admin")
            if request.url.path.startswith(("/admin/ver-como/", "/erp/ver-como/")):  # saltar a otro usuario o volver
                return await call_next(request)
        ok, motivo = acceso.en_horario(op)
        if not ok and not viendo:  # fuera de horario o usuario desactivado: se cierra la sesión
            r = RedirectResponse("/login?error=" + quote(motivo), status_code=303)
            r.delete_cookie(seguridad.COOKIE)
            return r
        from . import accesos as _accesos
        desvio = _accesos.guardia(request, op)  # cambio de clave obligatorio y usuarios «solo ERP»
        if desvio:
            return desvio
        if not acceso.puede(op, request.method, request.url.path):
            return _sin_permiso(request)
    return await call_next(request)


@app.middleware("http")
async def _cookies_seguras(request: Request, call_next):
    """Detrás del proxy inverso externo con HTTPS (sistema.inventa.red): si el navegador entró por https
    (X-Forwarded-Proto, que Caddy y uvicorn aceptan del proxy), las cookies de sesión salen con Secure.
    Por http directo a la IP (red local) siguen como siempre, para no romper el acceso local."""
    resp = await call_next(request)
    if request.url.scheme == "https":
        resp.raw_headers[:] = [(k, v + b"; Secure") if k.lower() == b"set-cookie" and b"secure" not in v.lower() else (k, v)
                               for k, v in resp.raw_headers]
    return resp


@app.middleware("http")
async def _cache_estaticos(request: Request, call_next):
    """Archivos estáticos con ?v= (cambia al desplegar): caché larga en el navegador. Sin ?v=, una hora."""
    resp = await call_next(request)
    if request.url.path.startswith("/static/") and resp.status_code == 200:
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if "v" in request.query_params else "public, max-age=3600"
    return resp


# compresión gzip de páginas, estilos y scripts (texto: baja 70-80 %)
from starlette.middleware.gzip import GZipMiddleware as _GZip
app.add_middleware(_GZip, minimum_size=1000)


_FORMAS = [0.0, []]


def _formas_pago() -> list:
    """Formas de pago usadas (filtro de Pagos y Transacciones): la consulta recorre todas las operaciones, se guarda 10 min."""
    import time as _t
    if _t.time() - _FORMAS[0] > 600:
        _FORMAS[1] = [r["forma_pago"] for r in filas("SELECT DISTINCT forma_pago FROM operaciones WHERE forma_pago<>'' ORDER BY 1")]
        _FORMAS[0] = _t.time()
    return _FORMAS[1]


def _ver_como(request):
    from .accesos import viendo_como
    try:
        return viendo_como(request)
    except Exception:  # noqa: BLE001
        return None


def _sin_permiso(request: Request):
    """El operador no tiene el permiso: aviso como MikroWISP, sin hacer la acción."""
    msg = "No tienes permiso para esta acción. Pide acceso al administrador."
    acepta = request.headers.get("accept", "")
    if request.url.path.endswith(".json") or "application/json" in acepta and "text/html" not in acepta:
        return JSONResponse({"estado": "error", "salida": msg}, status_code=403)
    if request.method != "GET":
        ref = request.headers.get("referer") or "/"
        u = ref.split("#")[0]
        u = re.sub(r"([?&])(ok|error)=[^&]*&?", r"\1", u).rstrip("?&")
        return RedirectResponse(u + ("&" if "?" in u else "?") + "error=" + quote(msg), status_code=303)
    return pagina(request, "sin_permiso.html", mensaje=msg, status_code=403)


ESTILOS = ("clasico", "moderno", "inventa", "tabler", "corporativo")  # clásico (el de siempre), moderno, colores de Inventa, Tabler y Corporativo
NOMBRES_ESTILO = {"clasico": "Clásico", "moderno": "Moderno", "inventa": "Inventa", "tabler": "Tabler", "corporativo": "Corporativo"}


def temas_permitidos() -> list:
    """Aspectos que los usuarios pueden elegir (Ajustes › Aspecto de usuarios, iw_ajustes temas_permitidos). El tema por defecto siempre entra."""
    import json
    try:
        v = json.loads(valor("SELECT valor FROM iw_ajustes WHERE clave='temas_permitidos'") or "null")
        ok = [e for e in ESTILOS if e in v] if isinstance(v, list) else list(ESTILOS)
        d = valor("SELECT valor FROM iw_ajustes WHERE clave='sistema_tema'")
        if d in ESTILOS and d not in ok:
            ok.insert(0, d)
        return ok or ["clasico"]
    except Exception:  # noqa: BLE001
        return list(ESTILOS)
TEMA_DEF = {"color": "#2f6fd6", "barra_fija": 1, "barra_oscura": 0, "menu_fijo": 1, "menu_grid": 1, "menu_degradado": 0,
            "estilo": "clasico", "modo": "claro", "idioma": "es"}  # estilo: aspecto · modo: claro/oscuro/auto · idioma: es/en


def tema_de(op) -> dict:
    """Preferencias de «Diseño y Colores» de cada operador (iw_ajustes tema_<id>), como el panel lateral de MikroWISP."""
    import json
    t = dict(TEMA_DEF)
    try:  # tema por defecto de Ajustes › General (cada usuario puede elegir otro en Mi perfil)
        d = valor("SELECT valor FROM iw_ajustes WHERE clave='sistema_tema'")
        if d in ESTILOS:
            t["estilo"] = d
        v = valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c=f"tema_{int(op['id'])}") if op else None
        if v:
            guardado = json.loads(v)
            t.update({k: x for k, x in guardado.items() if k in TEMA_DEF and k != "estilo"})
            if t.get("modo") not in ("claro", "oscuro", "auto"):
                t["modo"] = "claro"
            if t.get("idioma") not in ("es", "en"):
                t["idioma"] = "es"
            # el usuario eligió su tema (los guardados antes del tema por defecto solo cuentan si no eran «clásico»)
            if guardado.get("estilo") in ESTILOS and (guardado.get("estilo_propio") or guardado.get("estilo") != "clasico"):
                t["estilo"] = guardado["estilo"]
        permitidos = temas_permitidos()  # un aspecto que el administrador ya no ofrece vuelve al tema por defecto
        if t["estilo"] not in permitidos:
            t["estilo"] = d if d in permitidos else permitidos[0]
    except Exception:  # noqa: BLE001
        pass
    return t


def _contadores(menu, op):
    """Número de pendientes junto al ítem del menú (Julio 18/12: cambios de equipo por aprobar, solo para coordinación)."""
    try:
        from . import acceso
        if not op or not acceso.puede(op, "POST", "/erp/ordenes/1/cambio/aprobar"):
            return menu
        from .ordenes import cambios_por_aprobar
        n = cambios_por_aprobar()
        if not n:
            return menu
        for m in menu:
            subs = m.get("subs") if isinstance(m, dict) else None
            for i, it in enumerate(subs or []):
                if isinstance(it, (list, tuple)) and len(it) > 1 and it[1] == "/erp/ordenes":
                    subs[i] = (f"{it[0]} ({n} por aprobar)",) + tuple(it[1:])
    except Exception:  # noqa: BLE001
        pass
    return menu


def pagina(request: Request, nombre: str, **ctx) -> HTMLResponse:
    from .menu import filtrar, marcar
    op = getattr(request.state, "op", None)
    from . import acceso
    status = ctx.pop("status_code", 200)
    from .accesos import menu_de, segundos_refresco
    if op:  # solo devuelve algo en las pantallas de Ajustes
        from .ajustes import navegacion
        ctx["aj_nav"] = navegacion(request, nombre, ctx)
        if not ctx["aj_nav"]:
            from .navegacion import barra
            ctx["nav_b"] = barra(request, ctx)
    return plantillas.TemplateResponse(request, nombre, {"op": op, "menu": _contadores(filtrar(menu_de(op, marcar(request.url.path, request.url.query)), op), op),
                                                         "tema": tema_de(op) if op else TEMA_DEF, "temas_ok": temas_permitidos(), "acceso_js": acceso.reglas_js(op),
                                                         "puede": lambda p: acceso.puede_permiso(op, p),
                                                         "refresco": segundos_refresco(request, op) if status == 200 else 0,
                                                         "ver_como": _ver_como(request), **ctx}, status_code=status)


@app.post("/tema")
async def tema_guardar(request: Request):
    import json
    import re as _re
    d = await request.json()
    t = {k: v for k, v in tema_de(request.state.op).items() if k in TEMA_DEF}  # se parte de lo guardado: solo cambia lo enviado
    for k in TEMA_DEF:
        if k not in d:
            continue
        if k == "color":
            if _re.fullmatch(r"#[0-9a-fA-F]{6}", str(d.get("color", ""))):
                t["color"] = d["color"]
        elif k == "estilo":
            if d.get("estilo") in temas_permitidos():  # solo los aspectos que el administrador dejó elegir
                t["estilo"] = d["estilo"]
        elif k == "modo":
            t["modo"] = d.get("modo") if d.get("modo") in ("claro", "oscuro", "auto") else "claro"
        elif k == "idioma":
            t["idioma"] = d.get("idioma") if d.get("idioma") in ("es", "en") else "es"
        elif k in d:
            t[k] = 1 if d[k] else 0
    t["estilo_propio"] = 1  # desde aquí el usuario manda sobre el tema por defecto
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES (:c, :v) ON DUPLICATE KEY UPDATE valor=:v"),
                  {"c": f"tema_{int(request.state.op['id'])}", "v": json.dumps(t)})
    return JSONResponse({"ok": True})


from fastapi.exceptions import RequestValidationError as _RVE
from fastapi.exception_handlers import request_validation_exception_handler as _rve_def


@app.exception_handler(_RVE)
async def _filtros_vacios(request: Request, exc: _RVE):
    """Un filtro numérico en «Todos» llega vacío (?vehiculo=). En vez de mostrar el error JSON, se vuelve a abrir la misma
    página sin esos parámetros vacíos (toman su valor por defecto)."""
    vacios = {e["loc"][1] for e in exc.errors() if len(e.get("loc", ())) == 2 and e["loc"][0] == "query" and e.get("input") in ("", None)}
    if request.method == "GET" and vacios and len(vacios) == len(exc.errors()):
        from urllib.parse import urlencode as _ue
        q = [(k, v) for k, v in request.query_params.multi_items() if not (k in vacios and v == "")]
        return RedirectResponse(request.url.path + ("?" + _ue(q) if q else ""), status_code=303)
    return await _rve_def(request, exc)


# Julio 19/12: una foto de celular sin nombre de archivo llega como campo de texto y Starlette la cortaba en 1 MB (error 400)
from starlette.formparsers import MultiPartParser as _MPP
_MPP.max_part_size = 25 * 1024 * 1024
from starlette.exceptions import HTTPException as _SHE
from fastapi.exception_handlers import http_exception_handler as _he_def


@app.exception_handler(_SHE)
async def _metodo_no_permitido(request: Request, exc: _SHE):
    """Julio 19/12: un técnico vio {"detail":"Method Not Allowed"}. Pasa cuando el celular recarga (GET) la dirección de un
    envío (POST), p. ej. al volver de la cámara. Se anota la ruta en iw_errores y se lleva a una página útil en vez del JSON."""
    if exc.status_code != 405 or request.method != "GET":
        return await _he_def(request, exc)
    try:
        op = getattr(request.state, "op", None) or {}
        with engine.begin() as c:
            c.execute(text("INSERT INTO iw_errores (metodo, ruta, operador, error, detalle) VALUES ('GET', :r, :o, '405 recarga de un envío', :d)"),
                      {"r": str(request.url.path)[:500], "o": int(op.get("id") or 0), "d": (request.headers.get("referer") or "")[:500]})
    except Exception:  # noqa: BLE001
        pass
    p = request.url.path
    destino = "/erp/tecnico" if p.startswith(("/erp/fotos", "/erp/ordenes", "/erp/tecnico", "/almacen/consumo", "/erp/recojo")) else "/"
    ref = request.headers.get("referer") or ""
    if ref.startswith(str(request.base_url)) and ref.rstrip("/") != str(request.url).rstrip("/"):
        destino = ref
    sep = "&" if "?" in destino else "?"
    return RedirectResponse(destino + sep + "error=" + quote("La página se recargó antes de terminar. Revisa si se guardó y, si no, vuelve a intentarlo."), status_code=303)


@app.exception_handler(Exception)
async def error_inesperado(request: Request, exc: Exception):
    """Cualquier error no previsto: se guarda (iw_errores) y el usuario ve una página clara en vez de «Internal Server Error»."""
    import traceback
    codigo = 0
    try:
        op = getattr(request.state, "op", None) or {}
        with engine.begin() as c:
            c.execute(text("CREATE TABLE IF NOT EXISTS iw_errores (id INT AUTO_INCREMENT PRIMARY KEY, fecha DATETIME DEFAULT CURRENT_TIMESTAMP, "
                           "metodo VARCHAR(8) NOT NULL DEFAULT '', ruta VARCHAR(500) NOT NULL DEFAULT '', operador INT NOT NULL DEFAULT 0, "
                           "error VARCHAR(500) NOT NULL DEFAULT '', detalle MEDIUMTEXT, KEY f (fecha))"))
            codigo = c.execute(text("INSERT INTO iw_errores (metodo, ruta, operador, error, detalle) VALUES (:m, :r, :o, :e, :d)"),
                               {"m": request.method, "r": (request.url.path + ("?" + request.url.query if request.url.query else ""))[:500],
                                "o": int(op.get("id") or 0), "e": f"{type(exc).__name__}: {exc}"[:500],
                                "d": "".join(traceback.format_exception(exc))[-20000:]}).lastrowid
    except Exception:  # noqa: BLE001
        pass
    if request.url.path.endswith(".json") or "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": False, "error": "Error interno", "codigo": codigo}, status_code=500)
    try:
        return pagina(request, "error.html", codigo=codigo, status_code=500)
    except Exception:  # noqa: BLE001
        return HTMLResponse(f"Error interno (código #{codigo})", status_code=500)


@app.get("/salud")
def salud():
    return {"ok": True, "clientes": valor("SELECT COUNT(*) FROM usuarios")}


def _textos_login() -> dict:
    """Textos del login editables en Ajustes > General (iw_ajustes login_*)."""
    try:
        v = {x["clave"]: x["valor"] for x in filas("SELECT clave, valor FROM iw_ajustes WHERE clave LIKE 'login\\_%'")}
    except Exception:  # noqa: BLE001
        v = {}
    return {"saludo": v.get("login_saludo") or "BIENVENIDO A", "titulo": v.get("login_titulo") or "INVENTA",
            "texto": v.get("login_texto") or "Inventa ISP · Gestión de clientes, red y facturación de Inventa Telecom. Fibra e internet inalámbrico en un solo lugar.",
            "etiquetas": [e.strip() for e in (v.get("login_etiquetas") or "Clientes,Red,Facturación").split(",") if e.strip()][:6],
            "subtitulo": v.get("login_subtitulo") or "Ingresa con tu usuario del sistema para gestionar clientes, red y facturación.",
            "estilo": valor("SELECT valor FROM iw_ajustes WHERE clave='sistema_tema'") or "clasico"}  # el login toma el aspecto del tema por defecto


@app.get("/admin")
def admin_inicio():
    return RedirectResponse("/", status_code=303)


@app.get("/admin/login", response_class=HTMLResponse)
@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return pagina(request, "login.html", error=None, tl=_textos_login())


@app.post("/admin/login")
@app.post("/login")
def login(request: Request, usuario: str = Form(...), clave: str = Form(...)):
    op = seguridad.autenticar(usuario, clave)
    if not op:
        return pagina(request, "login.html", error="Usuario o contraseña incorrectos", tl=_textos_login())
    r = RedirectResponse("/", status_code=303)
    r.set_cookie(seguridad.COOKIE, seguridad.crear_cookie(op), httponly=True, samesite="lax",
                 max_age=seguridad.DURACION)
    return r


@app.get("/salir")
def salir():
    r = RedirectResponse("/admin/login", status_code=303)
    r.delete_cookie(seguridad.COOKIE)
    return r


@app.get("/", response_class=HTMLResponse)
def inicio(request: Request):
    hoy = date.today()
    mes = hoy.replace(day=1)
    mes_ant = (mes - timedelta(days=1)).replace(day=1)
    estados = {r["estado"]: r["n"] for r in filas("SELECT estado, COUNT(*) n FROM usuarios GROUP BY estado")}
    tickets = {r["estado"]: r["n"] for r in filas("SELECT estado, COUNT(*) n FROM soporte GROUP BY estado")}
    routers = {r["estado"]: r["n"] for r in filas("SELECT estado, COUNT(*) n FROM server GROUP BY estado")}

    def resumen_mes(desde, hasta):
        return {
            "pagos": fila("SELECT COUNT(*) n, COALESCE(SUM(cobrado),0) m FROM operaciones WHERE fecha_pago>=:d AND fecha_pago<:h", d=desde, h=hasta),
            "pagadas": fila("SELECT COUNT(*) n, COALESCE(SUM(total),0) m FROM facturas WHERE estado='pagado' AND vencimiento>=:d AND vencimiento<:h", d=desde, h=hasta),
            "sin_pagar": fila("SELECT COUNT(*) n, COALESCE(SUM(total),0) m FROM facturas WHERE estado='No pagado' AND vencimiento>=:d AND vencimiento<:h", d=desde, h=hasta),
        }
    sig = (mes + timedelta(days=32)).replace(day=1)
    r = {
        "estados": estados, "tickets": tickets, "routers": routers,
        "registrados": sum(v for k, v in estados.items() if k != "RETIRADO"),
        "servicios_activos": valor("SELECT COUNT(*) FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE u.estado='ACTIVO'"),
        "no_pagadas": valor("SELECT COUNT(*) FROM facturas WHERE estado='No pagado'"),
        "vencidas": valor("SELECT COUNT(*) FROM facturas WHERE estado='No pagado' AND vencimiento < CURDATE()"),
        "cobrado_hoy": valor("SELECT COALESCE(SUM(cobrado),0) FROM operaciones WHERE fecha_pago >= CURDATE() AND fecha_pago < CURDATE() + INTERVAL 1 DAY"),
        "cobrado_mes": valor("SELECT COALESCE(SUM(cobrado),0) FROM operaciones WHERE fecha_pago >= :m", m=mes),
        "actual": resumen_mes(mes, sig), "anterior": resumen_mes(mes_ant, mes),
    }
    ultimos = filas(
        "SELECT o.fecha_pago, o.cobrado, o.forma_pago, u.id, u.nombre, l.username operador "
        "FROM (SELECT id, fecha_pago, cobrado, forma_pago, idcliente, operador FROM operaciones ORDER BY id DESC LIMIT 30) o "
        "JOIN usuarios u ON u.id=o.idcliente LEFT JOIN login l ON l.id=o.operador ORDER BY o.id DESC LIMIT 10")
    ahora = datetime.now()
    for x in ultimos:
        d = ahora - x["fecha_pago"]
        x["hace"] = (f"Hace {d.days} día{'s' if d.days > 1 else ''}" if d.days else
                     f"Hace {d.seconds // 3600} Horas" if d.seconds >= 3600 else f"Hace {d.seconds // 60} min")
    por_pop = filas(
        "SELECT sv.nodo, COUNT(*) total, SUM(u.estado='ACTIVO') activos, SUM(u.estado='SUSPENDIDO') suspendidos "
        "FROM usuarios u JOIN tblservicios s ON s.idcliente=u.id JOIN server sv ON sv.id=s.nodo "
        "WHERE u.estado<>'RETIRADO' GROUP BY sv.nodo ORDER BY total DESC")
    # Tráfico de los últimos 7 días (radacct) y últimos conectados, como el inicio de MikroWISP
    dias = [hoy - timedelta(days=i) for i in range(6, -1, -1)]
    trafico = {str(x["d"]): x for x in filas(
        "SELECT DATE(acctstarttime) d, COALESCE(SUM(acctoutputoctets),0) bajada, COALESCE(SUM(acctinputoctets),0) subida "
        "FROM radacct WHERE acctstarttime >= :d GROUP BY DATE(acctstarttime)", d=dias[0])}
    serie = [{"dia": d.strftime("%d/%m/%Y"), "gb": round(float((trafico.get(str(d)) or {}).get("bajada", 0) or 0) / 1073741824
                                                          + float((trafico.get(str(d)) or {}).get("subida", 0) or 0) / 1073741824, 2)} for d in dias]
    bajada = sum(float(x["bajada"] or 0) for x in trafico.values()) / 1073741824
    subida = sum(float(x["subida"] or 0) for x in trafico.values()) / 1073741824
    # en línea = sesión RADIUS abierta y con actualización reciente (los routers la refrescan cada pocos minutos);
    # una sesión sin cierre pero sin actualizar (RADIUS apagado, router reiniciado) no cuenta
    r["online"] = valor("SELECT COUNT(*) FROM radacct WHERE acctstoptime IS NULL AND COALESCE(acctupdatetime, acctstarttime) >= NOW() - INTERVAL 15 MINUTE")
    r["emisores"] = {x["estado"]: x["n"] for x in filas("SELECT estado, COUNT(*) n FROM emisores GROUP BY estado")}
    conectados = filas("SELECT ra.username, ra.acctstarttime, ra.framedipaddress ip, u.id, u.nombre FROM radacct ra "
                       "LEFT JOIN tblservicios s ON s.pppuser=ra.username LEFT JOIN usuarios u ON u.id=s.idcliente "
                       "WHERE ra.acctstarttime >= NOW() - INTERVAL 1 DAY ORDER BY ra.radacctid DESC LIMIT 10")
    emisores = filas("SELECT nombre, equipo, ip, estado FROM emisores ORDER BY nombre")
    return pagina(request, "inicio.html", r=r, ultimos=ultimos, por_pop=por_pop, serie=serie, bajada=bajada, subida=subida,
                  conectados=conectados, emisores=emisores, servidor=_datos_servidor(),
                  bl_activas=__import__("inventawisp.blacklist", fromlist=["x"]).activas())


def _datos_servidor() -> dict:
    """CPU, memoria, disco y última copia de seguridad de la VM de Inventa ISP."""
    import glob
    import os
    import shutil
    d = {"cores": os.cpu_count() or 0, "carga": ",".join(f"{x:.2f}" for x in os.getloadavg())}
    d["cpu"] = round(os.getloadavg()[0] * 100 / max(d["cores"], 1), 1)
    try:
        mem = {k: int(v.split()[0]) for k, v in (ln.split(":", 1) for ln in open("/proc/meminfo"))}
        d["mem_total"], d["mem_libre"] = mem["MemTotal"] / 1048576, mem.get("MemAvailable", mem["MemFree"]) * 100 / mem["MemTotal"]
    except Exception:  # noqa: BLE001
        d["mem_total"], d["mem_libre"] = 0, 0
    try:
        u = shutil.disk_usage("/backups" if os.path.isdir("/backups") else "/")
        d["disco_total"], d["disco_libre"] = u.total / 1073741824, u.free * 100 / u.total
    except OSError:
        d["disco_total"], d["disco_libre"] = 0, 0
    copias = sorted(glob.glob("/backups/*"), key=os.path.getmtime)
    if copias:
        h = (datetime.now().timestamp() - os.path.getmtime(copias[-1])) / 3600
        d["copia"] = (f"Hace {int(h)} Horas" if h >= 1 else "Hace menos de 1 hora") + f" ({os.path.getsize(copias[-1]) / 1048576:.0f} MB)"
    else:
        d["copia"] = "Sin copias"
    return d


# columnas de la lista de usuarios: clave -> (expresión para filtrar, expresión para ordenar, ¿agregada?)
COLS_CLIENTES = {
    "nombre": ("u.nombre", "u.nombre", False), "ip": ("s.ip", "MIN(INET_ATON(s.ip))", False),
    "fsusp": ("a.fecha_suspendido", "a.fecha_suspendido", False), "deuda": ("deuda", "deuda", True),
    "movil": ("u.movil", "u.movil", False), "router": ("sv.nodo", "pops", False),
    "instalado": ("DATE_FORMAT(s.instalado,'%d/%m/%Y')", "MAX(s.instalado)", False), "cedula": ("u.cedula", "u.cedula", False),
    "ppp": ("s.pppuser", "pppuser", False), "total": ("total_cobrar", "total_cobrar", True), "zona": ("z.zona", "z.zona", False),
    "vendedor": ("u.Vendedor", "u.Vendedor", False),
    # columnas adicionales ("Mostrar más columnas", como MikroWISP)
    "id": ("u.id", "u.id", False), "ipap": ("s.ipap", "ipap", False), "plan": ("p.plan", "planes", False),
    "dirp": ("u.direccion_principal", "u.direccion_principal", False), "dir": ("s.direccion", "direcciones", False),
    "mac": ("s.mac", "macs", False), "diapago": ("a.diapago", "a.diapago", False), "correo": ("u.correo", "u.correo", False),
    "telefono": ("u.telefono", "u.telefono", False), "codigo": ("u.codigo", "u.codigo", False),
    "pasarela": ("u.pasarela", "u.pasarela", False), "coord": ("s.coordenadas", "coords", False),
    "estrato": ("a.tipo_estrato", "a.tipo_estrato", False), "fretiro": ("a.fecha_retirado", "a.fecha_retirado", False),
    "telefonos": ("u.Telefonos", "u.Telefonos", False), "origen": ("u.origen", "u.origen", False),
    "status": ("u.estado", "u.estado", False),
    "precio": ("s.costo", "MAX(s.costo)", False),  # Julio 20/12: precio de cada servicio, como IP o PPPoE
}


@app.get("/clientes", response_class=HTMLResponse)
def clientes(request: Request, q: str = "", estado: str = "", pagina_n: int = 1, n: int = 15,
             orden: str = "instalado", dir: str = "desc", exportar: str = ""):
    # El filtrado queda en memoria por operador (como MikroWISP): estado, búsqueda, filtros por columna, orden y filas por página.
    from urllib.parse import urlencode
    clave = f"usuarios_filtro_{request.state.op['id']}"
    qp = dict(request.query_params)
    guardables = {k: v for k, v in qp.items() if k in ("estado", "q", "n", "orden", "dir") or (k.startswith("c_") and v)}
    if "reset" in qp:
        with engine.begin() as cx:
            cx.execute(text("DELETE FROM iw_ajustes WHERE clave=:k"), {"k": clave})
        return RedirectResponse("/clientes?estado=", status_code=303)
    # Julio 18/12: ventas (supervisor, jefe de ventas, vendedor) no ven la lista de clientes: solo el que buscan
    solo_busca = False
    try:
        _lid = int(request.state.op.get("id") or 0)
        solo_busca = _lid != 1 and (valor("SELECT COALESCE(NULLIF(a.perfil, ''), p.rol) FROM login l LEFT JOIN iw_erp_acceso a ON a.login_id=l.id "
                                          "LEFT JOIN iw_crm_personal p ON p.operador_id=l.id WHERE l.id=:i LIMIT 1", i=_lid) or "") \
            in ("supervisor", "jefe_ventas", "vendedor", "jefe_planta")
    except Exception:  # noqa: BLE001
        pass
    if not qp and not solo_busca:
        prev = valor("SELECT valor FROM iw_ajustes WHERE clave=:k", k=clave)
        if prev:
            return RedirectResponse("/clientes?" + prev, status_code=303)
    elif not exportar and guardables:
        with engine.begin() as cx:
            cx.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES (:k, :v)"), {"k": clave, "v": urlencode(guardables)})
    cond, having, p = ["1=1"], [], {}
    if q:
        # como MikroWISP: busca en todas las columnas visibles de la lista (incluye vendedor, teléfono, dirección, correo, router, zona)
        cond.append("(u.nombre LIKE :q OR u.cedula LIKE :q OR u.id = :qi OR s.pppuser LIKE :q OR s.ip LIKE :q OR u.movil LIKE :q "
                    "OR u.telefono LIKE :q OR u.Vendedor LIKE :q OR u.correo LIKE :q OR u.direccion_principal LIKE :q OR u.Telefonos LIKE :q "
                    "OR sv.nodo LIKE :q OR s.mac LIKE :q)")
        p.update(q=f"%{q}%", qi=int(q) if q.isdigit() else -1)
    filtros_col = {}
    for k, (col, _, agregada) in COLS_CLIENTES.items():
        v = (request.query_params.get("c_" + k) or "").strip()
        if not v:
            continue
        filtros_col["c_" + k] = v
        (having if agregada else cond).append(f"{col} LIKE :c_{k}")
        p["c_" + k] = f"%{v}%"
    if estado:
        cond.append("u.estado = :e")
        p["e"] = estado
    _rr = acceso.sql_routers(request.state.op, "u.id")
    if _rr:
        cond.append(_rr)
    if solo_busca:
        exportar = ""
        if len(q.strip()) < 3:
            cond.append("1=0")
    where = " AND ".join(cond)
    hav = (" HAVING " + " AND ".join(having)) if having else ""
    base = ("FROM usuarios u LEFT JOIN tblservicios s ON s.idcliente=u.id LEFT JOIN server sv ON sv.id=s.nodo "
            "LEFT JOIN perfiles p ON p.id=s.idperfil AND s.tiposervicio='internet' "
            "LEFT JOIN tblavisouser a ON a.cliente=u.id LEFT JOIN zonas z ON z.id=a.zona")
    campos = ("SELECT u.id, u.nombre, u.cedula, u.estado, u.movil, a.fecha_suspendido, z.zona, u.Vendedor vendedor, "
              " GROUP_CONCAT(s.ip ORDER BY s.id SEPARATOR ', ') ip, GROUP_CONCAT(s.pppuser ORDER BY s.id SEPARATOR ', ') pppuser, "
              " GROUP_CONCAT(FORMAT(COALESCE(s.costo,0),2) ORDER BY s.id SEPARATOR '| ') precios, "
              " GROUP_CONCAT(COALESCE(sv.nodo,'') ORDER BY s.id SEPARATOR ', ') pops, MIN(s.instalado) instalado, "
              " GROUP_CONCAT(DATE_FORMAT(s.instalado,'%d/%m/%Y') ORDER BY s.id SEPARATOR ', ') instalados, SUM(s.costo) total_cobrar, "
              " (SELECT COALESCE(SUM(f.total),0) FROM facturas f WHERE f.idcliente=u.id AND f.estado='No pagado') deuda, "
              " (SELECT COUNT(*) FROM facturas f WHERE f.idcliente=u.id AND f.estado='No pagado') n_deuda, "
              " GROUP_CONCAT(DISTINCT s.ipap SEPARATOR ', ') ipap, GROUP_CONCAT(DISTINCT p.plan SEPARATOR ', ') planes, "
              " MAX(CASE WHEN p.id IS NOT NULL AND ROUND(COALESCE(s.costo,0),2)<>ROUND(COALESCE(p.costo,0),2) THEN 1 ELSE 0 END) precio_dif, "
              " GROUP_CONCAT(DISTINCT NULLIF(s.direccion,'') SEPARATOR ' / ') direcciones, GROUP_CONCAT(DISTINCT NULLIF(s.mac,'') SEPARATOR ', ') macs, "
              " GROUP_CONCAT(DISTINCT NULLIF(s.coordenadas,'') SEPARATOR ' / ') coords, u.direccion_principal, u.correo, u.telefono, u.codigo, "
              " u.pasarela, u.Telefonos telefonos, u.origen, a.diapago, a.tipo_estrato, a.fecha_retirado ")
    if having:
        total = valor(f"SELECT COUNT(*) FROM ({campos}{base} WHERE {where} GROUP BY u.id{hav}) x", **p)
    else:
        total = valor(f"SELECT COUNT(DISTINCT u.id) {base} WHERE {where}", **p)
    if solo_busca and total == 1:
        return RedirectResponse(f"/clientes/{valor(f'SELECT u.id {base} WHERE {where} LIMIT 1', **p)}", status_code=303)
    por_pag = n if n in (15, 25, 50, 100) else 15
    if exportar:
        por_pag, pagina_n = 100000, 1
    orden = orden if orden in COLS_CLIENTES else "instalado"
    dir = "asc" if dir == "asc" else "desc"
    expr_orden = COLS_CLIENTES[orden][1]
    if not having and not exportar and ("." in expr_orden or "(" in expr_orden):
        # rápido: primero solo los ids de la página (sin las sumas de deuda de los 4 000+ clientes), luego sus datos
        ids_pag = [int(r["id"]) for r in filas(f"SELECT u.id {base} WHERE {where} GROUP BY u.id ORDER BY {expr_orden} {dir}, u.nombre "
                                                f"LIMIT :lim OFFSET :off", lim=por_pag, off=(max(pagina_n, 1) - 1) * por_pag, **p)]
        pos = {i: k for k, i in enumerate(ids_pag)}
        lista = sorted(filas(f"{campos}{base} WHERE u.id IN ({','.join(map(str, ids_pag)) or '0'}) GROUP BY u.id"),
                       key=lambda x: pos.get(int(x["id"]), 0))
    else:
        lista = filas(f"{campos}{base} WHERE {where} GROUP BY u.id{hav} ORDER BY {expr_orden} {dir}, u.nombre "
                      f"LIMIT :lim OFFSET :off", lim=por_pag, off=(max(pagina_n, 1) - 1) * por_pag, **p)
    ids = [int(x["id"]) for x in lista]
    if ids and (not exportar or any(k in request.query_params.get("cols", "") for k in ("upago", "uvence"))):
        extra = {int(r["idcliente"]): r for r in filas(
            "SELECT idcliente, MAX(IF(estado='pagado', pago, NULL)) ultimo_pago, MAX(vencimiento) ultimo_vencimiento "
            f"FROM facturas WHERE idcliente IN ({','.join(map(str, ids))}) GROUP BY idcliente")}
        for x in lista:
            e = extra.get(int(x["id"])) or {}
            x["ultimo_pago"], x["ultimo_vencimiento"] = e.get("ultimo_pago"), e.get("ultimo_vencimiento")
    if exportar:
        return _exportar_clientes(lista, exportar, request.query_params.get("cols", ""))
    if solo_busca and not q.strip():
        return pagina(request, "clientes.html", lista=[], total=0, total_filas=0, q=q, estado=estado, etiquetas=CLIENTES_ETIQUETAS, fc=filtros_col,
                      orden=orden, dir=dir, ok="Busca al cliente por su DNI, nombre, Nº o usuario PPPoE", error="", pagina_n=1, por_pag=por_pag, paginas=0)
    return pagina(request, "clientes.html", lista=lista, total=total, total_filas=total, q=q, estado=estado,
                  etiquetas=CLIENTES_ETIQUETAS, fc=filtros_col, orden=orden, dir=dir, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""),
                  pagina_n=max(pagina_n, 1), por_pag=por_pag, paginas=(total + por_pag - 1) // por_pag)


CLIENTES_ETIQUETAS = {"nombre": "Nombre", "ip": "Ip", "fsusp": "Fecha suspendido", "deuda": "Deuda actual", "movil": "Movil",
                      "router": "Router", "instalado": "Instalado", "cedula": "Cedula", "ppp": "User PPP/Hotspot",
                      "total": "Total cobrar", "zona": "Zona", "vendedor": "Vendedor", "id": "Id", "ipap": "IP Receptor",
                      "upago": "Ultimo pago", "uvence": "Ultimo vencimiento", "estrato": "Tipo estrato", "dirp": "Direccion principal",
                      "dir": "Direccion", "mac": "Mac", "diapago": "Dia pago", "correo": "Correo", "telefono": "Telefono",
                      "plan": "Plan", "codigo": "Codigo", "pasarela": "Pasarela", "coord": "Coordenadas", "status": "Status",
                      "fretiro": "Fecha retirado", "telefonos": "Telefonos", "origen": "Origen", "precio": "Precio servicio"}
_CAMPO_EXP = {"nombre": "nombre", "ip": "ip", "fsusp": "fecha_suspendido", "deuda": "deuda", "movil": "movil", "router": "pops",
              "instalado": "instalado", "cedula": "cedula", "ppp": "pppuser", "total": "total_cobrar", "zona": "zona",
              "vendedor": "vendedor", "id": "id", "ipap": "ipap", "upago": "ultimo_pago", "uvence": "ultimo_vencimiento",
              "estrato": "tipo_estrato", "dirp": "direccion_principal", "dir": "direcciones", "mac": "macs", "diapago": "diapago",
              "correo": "correo", "telefono": "telefono", "plan": "planes", "codigo": "codigo", "pasarela": "pasarela",
              "coord": "coords", "status": "estado", "fretiro": "fecha_retirado", "telefonos": "telefonos", "origen": "origen",
              "precio": "precios"}


def _exportar_clientes(lista, formato, cols):
    """Exportar la lista filtrada completa (no solo la página): csv, excel o imprimir/PDF."""
    import csv
    import html as _h
    import io
    from fastapi.responses import Response
    claves = [c for c in cols.split(",") if c in _CAMPO_EXP] or ["nombre", "ip", "fsusp", "deuda", "movil", "router", "instalado", "cedula"]
    enc = [CLIENTES_ETIQUETAS[c] for c in claves]
    filas_ = [["" if x.get(_CAMPO_EXP[c]) is None else str(x.get(_CAMPO_EXP[c])) for c in claves] for x in lista]
    if formato == "csv":
        b = io.StringIO()
        w = csv.writer(b)
        w.writerow(enc)
        w.writerows(filas_)
        return Response("\ufeff" + b.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="usuarios.csv"'})
    tabla = ("<table border='1' cellspacing='0' cellpadding='4' style='border-collapse:collapse;font:12px Arial'><tr>" +
             "".join(f"<th style='background:#eee'>{_h.escape(e)}</th>" for e in enc) + "</tr>" +
             "".join("<tr>" + "".join(f"<td>{_h.escape(v)}</td>" for v in f) + "</tr>" for f in filas_) + "</table>")
    if formato == "excel":
        return Response("<html><head><meta charset='utf-8'></head><body>" + tabla + "</body></html>",
                        media_type="application/vnd.ms-excel",
                        headers={"Content-Disposition": 'attachment; filename="usuarios.xls"'})
    return HTMLResponse(f"<html><head><meta charset='utf-8'><title>Usuarios</title></head><body><h3 style='font:16px Arial'>Lista Usuarios "
                        f"({len(filas_)})</h3>{tabla}<script>window.print()</script></body></html>")


@app.get("/clientes/buscar.json")
def clientes_buscar(request: Request, q: str = ""):
    """Buscador del encabezado: sugerencias mientras se escribe (nombre, DNI/RUC, ID, IP, usuario PPP o móvil)."""
    from fastapi.responses import JSONResponse
    q = q.strip()
    if len(q) < 2:
        return JSONResponse([])
    lista = filas("SELECT u.id, u.nombre, u.estado, GROUP_CONCAT(DISTINCT sv.nodo SEPARATOR ', ') pops FROM usuarios u "
                  "LEFT JOIN tblservicios s ON s.idcliente=u.id LEFT JOIN server sv ON sv.id=s.nodo "
                  "WHERE (u.nombre LIKE :q OR u.cedula LIKE :q OR u.id=:qi OR s.ip LIKE :q OR s.pppuser LIKE :q OR u.movil LIKE :q) "
                  + ("AND " + acceso.sql_routers(request.state.op, "u.id") + " " if acceso.routers_de(request.state.op) else "") +
                  "GROUP BY u.id ORDER BY (u.id=:qi) DESC, (u.estado='ACTIVO') DESC, u.nombre LIMIT " + str(max(1, min(int(request.query_params.get("n") or 8), 30))),
                  q=f"%{q}%", qi=int(q) if q.isdigit() else -1)
    return JSONResponse([{"id": int(x["id"]), "nombre": x["nombre"] or "", "router": x["pops"] or "", "estado": x["estado"] or ""}
                         for x in lista])


@app.get("/clientes/{cid:int}", response_class=HTMLResponse)
def cliente(request: Request, cid: int, tab: str = "resumen", sub: str = "facturas"):
    c = fila("SELECT * FROM usuarios WHERE id=:i", i=cid)
    if not c or not acceso.cliente_permitido(request.state.op, cid):
        return pagina(request, "error.html", mensaje="Cliente no encontrado" if not c else "Ese cliente es de un router que no tienes permitido")
    from . import corporativo as _corp
    es_corp = _corp.es_corporativo(cid)  # la pestaña Corporativo solo aparece en clientes marcados desde Corporativo
    if tab == "corporativo" and not es_corp:
        return RedirectResponse(f"/clientes/{cid}", status_code=303)
    cobro = fila("SELECT * FROM tblavisouser WHERE cliente=:i", i=cid)
    servicios = filas(
        "SELECT s.id, s.pppuser, s.ip, s.mac, s.instalado, s.costo, s.direccion, s.descripcion, s.status_user, s.onu_sn, s.coordenadas, "
        "pf.plan, pf.velocidad, pf.costo plan_costo, sv.nodo FROM tblservicios s LEFT JOIN perfiles pf ON pf.id=s.idperfil "
        "LEFT JOIN server sv ON sv.id=s.nodo WHERE s.idcliente=:i", i=cid)
    deuda = valor("SELECT COALESCE(SUM(total),0) FROM facturas WHERE idcliente=:i AND estado='No pagado'", i=cid)
    saldo = valor("SELECT COALESCE(SUM(monto),0) FROM saldos WHERE iduser=:i AND estado='no cobrado'", i=cid)
    zonas = filas("SELECT id, zona FROM zonas ORDER BY zona")
    prox = None
    if cobro:
        hoy = date.today()
        dia = max(1, min(int(cobro["diapago"] or 1), 28))
        pago = hoy.replace(day=dia) if hoy.day < dia else (hoy.replace(day=1) + timedelta(days=32)).replace(day=dia)
        prox = {"pago": pago, "factura": pago - timedelta(days=int(cobro["diafactura"] or 0)),
                "sms": pago + timedelta(days=int(cobro["avisosms"] or 0)),
                "corte": pago + timedelta(days=int(cobro["corteautomatico"] or 0))}
    d = {}
    if tab == "servicios":
        d["equipos"] = filas("SELECT a.id, a.serial_producto serie, a.mac_producto mac, a.fecha_salida fecha, a.costo, a.estado, "
                             "p.producto equipo FROM almacen a LEFT JOIN productos p ON p.id=a.productoid WHERE a.userid=:i", i=cid)
        d["voip"] = filas("SELECT v.*, p.plan FROM tblserviciosvoip v LEFT JOIN perfilesvoip p ON p.id=v.idperfil WHERE v.cliente=:i", i=cid)
        d["alquileres"] = filas("SELECT a.*, p.producto FROM alquileres a LEFT JOIN productos p ON p.id=a.productoid WHERE a.userid=:i "
                                "ORDER BY a.id DESC", i=cid)
    elif tab == "facturacion":
        if sub == "facturas":
            d["facturas"] = filas("SELECT f.id, f.legal, f.emitido, f.vencimiento, f.pago, f.total, f.iva_igv, f.cobrado, f.estado, f.forma, f.tipo, "
                                  "(SELECT MAX(o.id) FROM operaciones o WHERE o.nfactura=f.id) op "
                                  "FROM facturas f WHERE f.idcliente=:i ORDER BY f.id DESC", i=cid)
        elif sub == "transacciones":
            d["pagos"] = filas("SELECT o.id, o.fecha_pago, o.nfactura, o.cobrado, o.comision, o.saldo, o.forma_pago, o.transaccion, l.username operador "
                               "FROM operaciones o LEFT JOIN login l ON l.id=o.operador WHERE o.idcliente=:i ORDER BY o.id DESC", i=cid)
        elif sub == "saldos":
            d["saldos"] = filas("SELECT id, idorigen, iddestino, fecha, monto, estado, descripcion FROM saldos WHERE iduser=:i ORDER BY id DESC", i=cid)
    elif tab == "tickets":
        d["tickets"] = filas("SELECT s.id, dp.dp departamento, s.asunto, COALESCE(NULLIF(lt.nombre,''), 'No asignado') tecnico, s.fecha_soporte, s.estado, "
                             "s.operador solicitante, s.lastdate FROM soporte s LEFT JOIN departamentos dp ON dp.id=s.dp LEFT JOIN login lt ON lt.id=s.idsoporte "
                             "WHERE s.idcliente=:i ORDER BY s.id DESC", i=cid)
    elif tab == "mensajes":
        d["plantillas"] = filas("SELECT id, tipoaviso, asuntofactura FROM formatos WHERE tipoaviso IN "
                                "('email','newuser','newfactura','confirmacion','avisocorte','publicidad') ORDER BY id")
        d["remitente"] = valor("SELECT value FROM tblconfiguration WHERE setting='correo_factura'")
        d["correos"] = filas("SELECT id, asunto, enviado, mailremitente, maildestino, estado, log FROM mail WHERE userid=:i "
                             "ORDER BY id DESC LIMIT 100", i=cid)
        d["sms"] = filas("SELECT id, enviado, ndestino, stado, mensaje, proveedor, error FROM smsmensajes WHERE user=:i ORDER BY id DESC LIMIT 100", i=cid)
        from .envio_correo import correos_malos
        d["correos_malos"] = correos_malos(cid)
    elif tab == "documentos":
        d["contratos"] = filas("SELECT id, numero_externo, titulo, fecha, inicio, fin, meses, firmado, estado FROM contratos WHERE idcliente=:i", i=cid)
        d["notas"] = filas("SELECT n.id, n.asunto, n.mensaje, n.fecha, n.adjuntos, n.tipo, n.portal, l.username operador FROM notas n "
                           "LEFT JOIN login l ON l.id=n.idoperador WHERE n.idcliente=:i ORDER BY n.id DESC", i=cid)
    elif tab == "corporativo":
        d.update(_corp.datos_ficha(cid, request))
    elif tab == "estadisticas":
        users = [s["pppuser"] for s in servicios if s["pppuser"]]
        hoy = date.today()
        desde = request.query_params.get("desde") or (hoy - timedelta(days=15)).isoformat()
        hasta = request.query_params.get("hasta") or hoy.isoformat()
        p_ = {"u": tuple(users) or ("-",), "d": desde, "h": hasta}
        cond = "username IN :u AND acctstarttime >= :d AND acctstarttime < DATE_ADD(:h, INTERVAL 1 DAY)"
        d["sesiones"] = filas(f"SELECT acctstarttime, acctstoptime, acctsessiontime, ROUND(acctoutputoctets/1048576) bajada, "
                              f"ROUND(acctinputoctets/1048576) subida, framedipaddress, callingstationid, nasipaddress "
                              f"FROM radacct WHERE {cond} ORDER BY radacctid DESC LIMIT 200", **p_) if users else []
        d["resumen"] = fila(f"SELECT COUNT(*) sesiones, COALESCE(SUM(acctsessiontime),0) seg, "
                            f"COALESCE(SUM(acctoutputoctets),0) bajada, COALESCE(SUM(acctinputoctets),0) subida "
                            f"FROM radacct WHERE {cond}", **p_) if users else {"sesiones": 0, "seg": 0, "bajada": 0, "subida": 0}
        por_dia = {str(x["dia"]): x for x in (filas(f"SELECT DATE(acctstarttime) dia, SUM(acctoutputoctets) b, SUM(acctinputoctets) s "
                                                     f"FROM radacct WHERE {cond} GROUP BY dia", **p_) if users else [])}
        dias, f0, f1 = [], date.fromisoformat(desde), date.fromisoformat(hasta)
        while f0 <= f1:
            x = por_dia.get(f0.isoformat(), {})
            dias.append({"dia": f0.strftime("%d/%m"), "b": round(float(x.get("b") or 0) / 1048576, 1), "s": round(float(x.get("s") or 0) / 1048576, 1)})
            f0 += timedelta(days=1)
        d["dias"], d["desde"], d["hasta"] = dias, desde, hasta
    elif tab == "log":
        # como MikroWISP: rango de fechas (mes actual por defecto), tipo de log y nombre del cliente en lugar de {{cliente}}
        import re as _re
        hoy_ = date.today()
        ld = request.query_params.get("ldesde") or hoy_.replace(day=1).isoformat()
        lh = request.query_params.get("lhasta") or ((hoy_.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)).isoformat()
        lt = request.query_params.get("ltipo", "")
        cond_l, pl = ["l.idcliente=:i", "DATE(l.fechalog) BETWEEN :d AND :h"], {"i": cid, "d": ld, "h": lh}
        if lt.isdigit():
            cond_l.append("l.tipolog=:t"); pl["t"] = int(lt)
        logs = filas("SELECT l.id, l.fechalog, l.log, l.data_cambios, l.operador idop, g.username operador FROM logsistema l "
                     f"LEFT JOIN login g ON g.id=l.operador WHERE {' AND '.join(cond_l)} ORDER BY l.id DESC LIMIT 2000", **pl)
        nom = _html.escape(c["nombre"] or "")
        for x in logs:
            t = _html.escape(x["log"] or "").replace("{{cliente}}", nom).replace("{{ cliente }}", nom)
            t = _re.sub(r"(Factura ID: (\d+))", lambda m: f'<a href="/facturas/{m.group(2)}/ver" data-modal="lg" style="color:inherit"><b>{m.group(1)}</b></a>', t)
            t = _re.sub(r"(Servicio ID: (\d+))", lambda m: f'<a href="/clientes/{cid}/servicios/{m.group(2)}" data-modal="lg" style="color:inherit;text-decoration:underline"><b>{m.group(1)}</b></a>', t)
            x["detalle"] = t
            x["op_txt"] = x["operador"] or ("[SISTEMA]" if not int(x["idop"] or 0) else "")
            x["fecha_txt"] = x["fechalog"].strftime("%d/%m/%Y %I:%M:%S %p").lower().replace("am", "am").replace("pm", "pm") if hasattr(x["fechalog"], "strftime") else x["fechalog"]
        d["logs"], d["ldesde"], d["lhasta"], d["ltipo"] = logs, ld, lh, lt
    from .clientes import campos_cobro_ficha
    from . import provision as _pv
    _pv._tabla()
    mk_creados = {int(x["servicio_id"]) for x in filas("SELECT servicio_id FROM iw_mk_objetos WHERE servicio_id IN (SELECT id FROM tblservicios WHERE idcliente=:c)", c=cid)}
    gestion = None  # Julio 19/12: tras subir de plan o reactivar a un cliente recuperado, coordinación registra la comisión
    qp = request.query_params
    if qp.get("gc"):
        from . import comisiones as _cm
        if _cm._puede(request, "gestion"):
            gestion = _cm.sugerencia(cid, qp.get("gc", ""), int(qp.get("gs") or 0) if str(qp.get("gs") or "").isdigit() else 0,
                                     int(qp.get("ga") or 0) if str(qp.get("ga") or "").isdigit() else 0)
            if gestion:
                gestion["gente"] = filas("SELECT id, nombre FROM login WHERE estado=1 ORDER BY nombre")
    return pagina(request, "cliente.html", c=c, gestion=gestion, cobro=cobro, servicios=servicios, mk_creados=mk_creados, deuda=deuda, saldo=saldo, zonas=zonas,
                  prox=prox, tab=tab, sub=sub, d=d, es_corp=es_corp, url_portal=valor("SELECT value FROM tblconfiguration WHERE setting='url_portal'"), nuevo=request.query_params.get("nuevo", ""), plantilla_sel=request.query_params.get("plantilla", ""), campos_cobro=campos_cobro_ficha() if sub == "configuracion" else [],
                  opc=__import__("inventawisp.clientes", fromlist=["opciones_cobro"]).opciones_cobro() if sub == "configuracion" else {},
                  montos_cargos=__import__("inventawisp.cargos", fromlist=["montos"]).montos(cid) if sub == "configuracion" else {},
                  ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""))


from . import tabla as _tabla  # noqa: E402

COLS_FACTURAS = {"id": ("f.id", "f.id"), "legal": ("f.legal", "f.legal"), "tipo": ("f.tipo", "f.tipo"), "cliente": ("u.nombre", "u.nombre"),
                 "emitido": ("DATE_FORMAT(f.emitido,'%d/%m/%Y')", "f.emitido"), "vencimiento": ("DATE_FORMAT(f.vencimiento,'%d/%m/%Y')", "f.vencimiento"),
                 "total": ("f.total", "f.total"), "saldo": ("f.saldo", "f.saldo"), "forma": ("f.forma", "f.forma"),
                 "cedula": ("u.cedula", "u.cedula"), "estado": ("f.estado", "f.estado")}
COLS_TRANS = {"id": ("o.id", "o.id"), "cliente": ("u.nombre", "u.nombre"), "factura": ("o.nfactura", "o.nfactura"), "legal": ("f.legal", "f.legal"),
              "transaccion": ("o.transaccion", "o.transaccion"), "tipo": ("o.forma_pago", "o.forma_pago"),
              "fecha": ("DATE_FORMAT(o.fecha_pago,'%d/%m/%Y %H:%i')", "o.fecha_pago"), "operador": ("l.username", "l.username"),
              "cobrado": ("o.cobrado", "o.cobrado")}


@app.get("/facturas", response_class=HTMLResponse)
def facturas(request: Request, estado: str = "", pop: int = 0, campo: str = "vencimiento", desde: str = "",
             hasta: str = "", q: str = "", pagina_n: int = 1, n: int = 15, exportar: str = ""):
    hoy = date.today()
    campo = "emitido" if campo == "emitido" else "vencimiento"
    desde = desde or hoy.replace(day=1).isoformat()
    hasta = hasta or ((hoy.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)).isoformat()
    cond, p = [f"f.{campo} BETWEEN :d AND :h"], {"d": desde, "h": hasta}
    if pop:
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=f.idcliente AND s.nodo=:pop)")
        p["pop"] = pop
    if acceso.routers_de(request.state.op):
        cond.append(acceso.sql_routers(request.state.op, "f.idcliente"))
    if q:
        cond.append("(u.nombre LIKE :q OR f.id = :qi OR f.legal = :qi OR u.cedula LIKE :q)")
        p.update(q=f"%{q}%", qi=int(q) if q.isdigit() else -1)
    base = " AND ".join(cond)
    resumen = filas(
        f"SELECT CASE WHEN f.estado='pagado' THEN 'Pagadas' WHEN f.estado='No pagado' AND f.vencimiento < CURDATE() "
        f"THEN 'Vencidas' WHEN f.estado='No pagado' THEN 'No pagadas' ELSE 'Anuladas' END grupo, COUNT(*) n, "
        f"SUM(f.iva_igv) imp, SUM(f.total) total, SUM(f.cobrado) cobrado FROM facturas f "
        f"JOIN usuarios u ON u.id=f.idcliente WHERE {base} GROUP BY grupo", **p)
    where = base
    if estado:
        where += " AND f.estado = :e"
        p["e"] = estado
    cc, cp, orden_sql, dt = _tabla.servidor(request, COLS_FACTURAS, "id")
    if cc:
        where += " AND " + " AND ".join(cc)
        p.update(cp)
    if exportar == "json":  # todas las facturas filtradas, con las columnas del export de MikroWISP
        def _f(v):
            return v.strftime("%d/%m/%Y") if hasattr(v, "strftime") else "00/00/0000"
        def _s(v):
            return f"S/. {float(v or 0):,.2f}"
        hoy_s = date.today()
        filas_x = []
        for x in filas(f"SELECT f.id, f.legal, f.tipo, u.nombre, u.id uid, f.emitido, f.vencimiento, f.pago, f.total, f.iva_igv, f.sub_total, "
                       f"f.cobrado, f.saldo, f.forma, f.estado, u.direccion_principal, u.cedula, u.movil, u.correo FROM facturas f "
                       f"JOIN usuarios u ON u.id=f.idcliente WHERE {where} ORDER BY f.id DESC LIMIT 50000", **p):
            venc = x["estado"] == "No pagado" and hasattr(x["vencimiento"], "year") and x["vencimiento"] < hoy_s
            filas_x.append([int(x["id"]), int(x["legal"] or 0), "SERVICIOS" if int(x["tipo"] or 0) == 2 else "LIBRE", x["nombre"], x["uid"],
                            _f(x["emitido"]), _f(x["vencimiento"]), _f(x["pago"]), _s(x["total"]), _s(x["iva_igv"]), _s(x["sub_total"]),
                            _s(x["cobrado"]), "", "", x["direccion_principal"] or "", _s(x["saldo"]), x["forma"] or "", x["cedula"] or "",
                            x["movil"] or "", x["correo"] or "", "VENCIDO" if venc else (x["estado"] or "").upper()])
        return JSONResponse({"titulo": "Lista de Facturas", "columnas": ["Nº Factura", "Nº legal", "Tipo", "Cliente", "ID Cliente", "F. Emitido",
                             "F. Vencimiento", "F. Pagado", "Total", "Impuesto", "SubTotal", "Cobrado", "Cobro Digital", "Referencia conekta",
                             "Dirección", "Saldo", "Forma de pago", "Nº Identificación", "Teléfono", "Correo Cliente", "Estado"], "filas": filas_x})
    tot = fila(f"SELECT COUNT(*) n, COALESCE(SUM(f.total),0) monto FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE {where}", **p)
    por_pag = n if n in (15, 25, 50, 100) else 15
    lista = filas(
        f"SELECT f.id, f.legal, f.tipo, f.emitido, f.vencimiento, f.pago, f.total, f.saldo, f.estado, f.forma, u.id uid, u.nombre, u.cedula, "
        f" (SELECT MAX(o.id) FROM operaciones o WHERE o.nfactura=f.id) op "
        f"FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE {where} "
        f"ORDER BY {orden_sql}, f.id DESC LIMIT :lim OFFSET :off",
        lim=por_pag, off=(max(pagina_n, 1) - 1) * por_pag, **p)
    pops = filas("SELECT id, nodo FROM server ORDER BY id")
    # resumen como MikroWISP: siempre las 4 filas y TOTALES
    por_g = {x["grupo"]: x for x in resumen}
    resumen = [por_g.get(g) or {"grupo": g, "n": 0, "imp": 0, "total": 0, "cobrado": 0} for g in ("Pagadas", "No pagadas", "Vencidas", "Anuladas")]
    resumen.append({"grupo": "TOTALES", **{k: sum((x[k] or 0) for x in resumen) for k in ("n", "imp", "total", "cobrado")}})
    return pagina(request, "facturas.html", lista=lista, tot=tot, total_filas=tot["n"], estado=estado, pop=pop, hoy=date.today().isoformat(),
                  pops=pops, campo=campo, desde=desde, hasta=hasta, q=q, pagina_n=max(pagina_n, 1),
                  resumen=resumen,
                  por_pag=por_pag, paginas=(tot["n"] + por_pag - 1) // por_pag, dt=dt)


@app.get("/facturas/{fid:int}/ver", response_class=HTMLResponse)
def factura_ver(request: Request, fid: int):
    """Ver Factura (ventana como MikroWISP): De / Para, detalle con Precio, Imp %, Cant. y pie de totales."""
    f = fila("SELECT f.*, u.nombre, u.telefono, u.movil FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=fid)
    if not f:
        return HTMLResponse("Factura no encontrada", status_code=404)
    items = filas("SELECT descripcion, cantidad, unidades, impuesto, montodescuento FROM facturaitems WHERE idfactura=:i ORDER BY id", i=fid)
    emp = {x["setting"]: x["value"] for x in filas("SELECT setting, value FROM tblconfiguration WHERE setting IN "
                                                   "('nombre_empresa','direccion_empresa','telefono_empresa')")}
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    v = f["vencimiento"]
    venc_txt = f"{v.day:02d} {meses[v.month - 1]} {v.year}" if hasattr(v, "year") else str(v)
    desc = sum(float(x["montodescuento"] or 0) for x in items)
    return pagina(request, "factura_ver.html", f=f, items=items, emp=emp, venc_txt=venc_txt, descuento=desc)


@app.get("/facturas/{fid:int}", response_class=HTMLResponse)
def factura(request: Request, fid: int):
    f = fila("SELECT f.*, u.nombre, u.cedula, u.direccion_principal FROM facturas f "
             "JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=fid)
    if not f:
        return pagina(request, "error.html", mensaje="Factura no encontrada")
    items = filas("SELECT descripcion, cantidad, impuesto, montodescuento FROM facturaitems WHERE idfactura=:i", i=fid)
    pagos = filas("SELECT id, fecha_pago, cobrado, forma_pago, transaccion FROM operaciones WHERE nfactura=:i", i=fid)
    sunat = fila("SELECT tipodoc, ruc, razon, total, aceptada_por_sunat, sunat_description, fecha "
                 "FROM factura_electronica_peru WHERE idfactura=:i ORDER BY id DESC LIMIT 1", i=fid)
    return pagina(request, "factura.html", f=f, items=items, pagos=pagos, sunat=sunat,
                  ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""))


# ---------------- Pagos ----------------
from urllib.parse import quote  # noqa: E402

from . import crud, pagos as _pagos  # noqa: E402


@app.get("/pagos/nuevo", response_class=HTMLResponse)
def pago_form(request: Request, cliente: int = 0, q: str = "", ok: str = "", error: str = "", factura: int = 0,
              tab: str = "registrar", comprobante: str = "", imprimir: str = ""):
    if comprobante:
        f = fila("SELECT id, idcliente FROM facturas WHERE id=:i", i=int(comprobante) if comprobante.isdigit() else -1)
        if not f:
            return RedirectResponse(f"/pagos/nuevo?error={quote('Comprobante no encontrado')}", status_code=303)
        return RedirectResponse(f"/pagos/nuevo?cliente={int(f['idcliente'])}&factura={int(f['id'])}", status_code=303)
    c = fila("SELECT id, nombre, cedula, estado FROM usuarios WHERE id=:i", i=cliente) if cliente and acceso.cliente_permitido(request.state.op, cliente) else None
    pend = filas("SELECT id, legal, emitido, vencimiento, total, tipo FROM facturas WHERE idcliente=:c AND estado='No pagado' "
                 "ORDER BY vencimiento, id", c=cliente) if c else []
    diapago = int(valor("SELECT diapago FROM tblavisouser WHERE cliente=:c", c=cliente) or 1) if c else 1
    ctx = {}
    if tab == "hoy":  # Pagos registrados: filtros como MikroWISP (por defecto hoy, cualquier operador)
        qp = request.query_params
        hoy_s = date.today().isoformat()
        fh = {"forma": qp.get("forma", ""), "desde": qp.get("desde") or hoy_s, "hasta": qp.get("hasta") or hoy_s,
              "zona": int(qp.get("zona") or 0), "operador": int(qp.get("operador") or 0), "pop": int(qp.get("pop") or 0)}
        cond, pr = ["o.fecha_pago >= :d", "o.fecha_pago < DATE_ADD(:h, INTERVAL 1 DAY)"], {"d": fh["desde"], "h": fh["hasta"]}
        if fh["forma"]:
            cond.append("o.forma_pago=:fo"); pr["fo"] = fh["forma"]
        if fh["operador"]:
            cond.append("o.operador=:op"); pr["op"] = fh["operador"]
        if fh["pop"]:
            cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=o.idcliente AND s.nodo=:pop)"); pr["pop"] = fh["pop"]
        if fh["zona"]:
            cond.append("EXISTS (SELECT 1 FROM tblavisouser a WHERE a.cliente=o.idcliente AND a.zona=:z)"); pr["z"] = fh["zona"]
        ctx["fh"] = fh
        ctx["f_formas"] = _formas_pago()
        ctx["f_ops"] = filas("SELECT id, CONCAT(COALESCE(NULLIF(nombre,''), username), IF(estado=1, '', ' (desactivado)')) username FROM login ORDER BY estado<>1, 2")  # filtros de historial: los desactivados al final
        ctx["f_pops"] = filas("SELECT id, nodo FROM server ORDER BY id")
        ctx["f_zonas"] = filas("SELECT id, zona FROM zonas ORDER BY zona")
        ctx["hoy"] = filas("SELECT o.id, o.idcliente, u.nombre, o.nfactura, f.legal, f.tipo ftipo, o.transaccion, o.forma_pago, o.fecha_pago, o.cobrado, o.comision "
                           "FROM operaciones o LEFT JOIN usuarios u ON u.id=o.idcliente LEFT JOIN facturas f ON f.id=o.nfactura "
                           f"WHERE {' AND '.join(cond)} ORDER BY o.id DESC LIMIT 5000", **pr)
        ctx["tot_hoy"] = {"cobrado": sum((x["cobrado"] or 0) for x in ctx["hoy"]), "comision": sum((x["comision"] or 0) for x in ctx["hoy"])}
    elif tab == "promesas":
        _pagos.tabla_promesas()
        ctx["promesas"] = filas("SELECT p.*, u.nombre, u.estado cli_estado, f.estado f_estado, l.username operador FROM iw_promesas p "
                                "LEFT JOIN usuarios u ON u.id=p.idcliente LEFT JOIN facturas f ON f.id=p.idfactura "
                                "LEFT JOIN login l ON l.id=p.operador WHERE p.estado<>'eliminada' AND (p.estado='activa' OR p.creado >= CURDATE() - INTERVAL 60 DAY) "
                                "ORDER BY p.estado='activa' DESC, p.fechalimite DESC")
    hoy = date.today()
    return pagina(request, "pago_nuevo.html", c=c, q=q, pend=pend, formas=_pagos.formas(), factura=factura, tab=tab,
                  ahora=datetime.now().strftime("%Y-%m-%dT%H:%M"), ok=ok, error=error, diapago=diapago,
                  limite=(hoy + timedelta(days=5)).isoformat(), limite_max=(hoy + timedelta(days=20)).isoformat(),
                  imprimir=imprimir if imprimir.startswith("/facturas/") else "", **ctx)


@app.get("/facturas/{fid:int}/pagar", response_class=HTMLResponse)
def factura_pagar(request: Request, fid: int):
    """Agregar pago a una factura (ventana chica como «Agregar pago» de MikroWISP)."""
    from .crud import Campo
    f = fila("SELECT id, idcliente, total, estado FROM facturas WHERE id=:i", i=fid)
    if not f or f["estado"] != "No pagado":
        return pagina(request, "form.html", titulo="Agregar pago", grupos=[], valores=None)
    fs = _pagos.formas()
    g = [("", [Campo("forma", "Forma de pago", "select", [("", "Seleccionar...")] + [(x["nombre"], x["nombre"]) for x in fs], requerido=True),
               Campo("detalle", "Detalle forma pago", "select", [("", "Ninguno")] + [(d, d) for x in fs for d in x["detalles"]]),
               Campo("operacion", "Nº transacción"),
               Campo("monto", "Monto", "lectura", prefijo="S/."), Campo("comision", "Comisión", "numero", prefijo="S/."),
               Campo("notas", "Notas", "area")])]
    return pagina(request, "form.html", titulo="Agregar pago", grupos=g, apilado=True, sin_cerrar=True, boton_borde=True, boton="Registrar pago",
                  valores={"monto": f"{float(f['total'] or 0):.2f}", "comision": "0"}, accion="/pagos/nuevo",
                  ocultos={"cliente": int(f["idcliente"]), "factura": fid, "tipopago": "1", "fecha": datetime.now().strftime("%Y-%m-%dT%H:%M")})


@app.post("/pagos/nuevo")
async def pago_guardar(request: Request):
    form = await request.form()
    cliente = int(form.get("cliente") or 0)
    ids = [int(x) for x in (form.get("facturas") or "").split(",") if x.strip().isdigit()] or [int(x) for x in form.getlist("factura")]
    op = request.state.op["id"]
    tipo = form.get("tipopago") or "1"
    try:
        if tipo == "3":
            lim = date.fromisoformat(form.get("fechalimite") or "")
            if lim > date.today() + timedelta(days=20) or lim < date.today():
                raise ValueError("La fecha límite debe estar entre hoy y 20 días")
            mk_p = _pagos.promesa(cliente, ids, lim, (form.get("notas") or "").strip(), op)
            msg_p = "Promesa de pago registrada hasta " + lim.strftime("%d/%m/%Y") + (" · Cliente ACTIVADO · " + mk_p if mk_p else "")
            return RedirectResponse(f"/pagos/nuevo?cliente={cliente}&ok={quote(msg_p)}", status_code=303)
        fecha = datetime.strptime(form.get("fecha") or "", "%Y-%m-%dT%H:%M")
        from decimal import Decimal as _D
        r = _pagos.registrar(cliente, ids, form.get("forma") or "", (form.get("operacion") or "").strip(),
                             fecha, op, comision=_D(form.get("comision") or "0"),
                             notas=(form.get("notas") or "").strip(), detalle=(form.get("detalle") or "").strip())
        extra = ""
        from sqlalchemy import text as _t
        with engine.begin() as cx:
            dp = int(form.get("diapago") or 0)
            if dp:
                cx.execute(_t("UPDATE tblavisouser SET diapago=:d WHERE cliente=:c AND diapago<>:d"), {"d": dp, "c": cliente})
        if tipo == "1":
            mk_txt = _pagos.activar_si_pagado(cliente, op, "pago")
            if mk_txt:
                extra = " · Cliente ACTIVADO" + (f" · {mk_txt}" if mk_txt != "activado" else "")
        msg = f"Pago registrado: {r['facturas']} factura(s) por {soles(r['total'])}, Nº legal {', '.join(map(str, r['legales']))}{extra}"
        imp = form.get("imprimir") or ""
        url = f"/pagos/nuevo?cliente={cliente}&ok={quote(msg)}"
        if imp in ("recibo", "ticket", "pdf") and ids:
            url += "&imprimir=" + quote(f"/facturas/{ids[0]}/{imp}")
        return RedirectResponse(url, status_code=303)
    except (_pagos.ErrorPago, ValueError) as e:
        return RedirectResponse(f"/pagos/nuevo?cliente={cliente}&error={quote(str(e))}", status_code=303)


@app.post("/pagos/promesas/{pid:int}/eliminar")
def promesa_eliminar(pid: int):
    from sqlalchemy import text as _t
    _pagos.tabla_promesas()
    with engine.begin() as cx:
        cx.execute(_t("UPDATE iw_promesas SET estado='eliminada', cerrada=NOW() WHERE id=:i AND estado='activa'"), {"i": pid})
    return RedirectResponse("/pagos/nuevo?tab=promesas&ok=" + quote("Promesa eliminada"), status_code=303)


@app.get("/transacciones", response_class=HTMLResponse)
def transacciones(request: Request, desde: str = "", hasta: str = "", forma: str = "", operador: int = 0,
                  pop: int = 0, zona: int = 0, pagina_n: int = 1, n: int = 15, hdesde: str = "00:00", hhasta: str = "23:59"):
    hoy = date.today()
    desde = desde or hoy.replace(day=1).isoformat()
    hasta = hasta or hoy.isoformat()
    cond, p = ["o.fecha_pago >= :d", "o.fecha_pago < DATE_ADD(:h, INTERVAL 1 DAY)"], {"d": desde, "h": hasta}
    if (hdesde or "00:00") > "00:00" or (hhasta or "23:59") < "23:59":
        cond.append("TIME(o.fecha_pago) BETWEEN :hd AND :hh")
        p.update(hd=(hdesde or "00:00") + ":00", hh=(hhasta or "23:59") + ":59")
    if forma:
        cond.append("o.forma_pago = :fo")
        p["fo"] = forma
    if operador:
        cond.append("o.operador = :op")
        p["op"] = operador
    if pop:
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=o.idcliente AND s.nodo=:pop)")
        p["pop"] = pop
    if acceso.routers_de(request.state.op):
        cond.append(acceso.sql_routers(request.state.op, "o.idcliente"))
    if zona:
        cond.append("EXISTS (SELECT 1 FROM tblavisouser a WHERE a.cliente=o.idcliente AND a.zona=:zona)")
        p["zona"] = zona
    cc, cp, orden_sql, dt = _tabla.servidor(request, COLS_TRANS, "fecha")
    cond += cc
    p.update(cp)
    where = " AND ".join(cond)
    uniones = ("JOIN usuarios u ON u.id=o.idcliente LEFT JOIN facturas f ON f.id=o.nfactura "
               "LEFT JOIN login l ON l.id=o.operador") if cc else ""
    tot = fila(f"SELECT COUNT(*) n, COALESCE(SUM(o.cobrado),0) monto, COALESCE(SUM(o.comision),0) comision "
               f"FROM operaciones o {uniones} WHERE {where}", **p)
    por_forma = filas(f"SELECT o.forma_pago, COUNT(*) n, SUM(o.cobrado) monto FROM operaciones o {uniones} WHERE {where} "
                      f"GROUP BY o.forma_pago ORDER BY monto DESC", **p)
    por_pag = n if n in (15, 25, 50, 100) else 15
    lista = filas(
        f"SELECT o.id, o.fecha_pago, o.nfactura, f.legal, f.tipo ftipo, o.transaccion, o.forma_pago, o.cobrado, o.comision, o.meses, "
        f" o.descripcion, o.descripcion_pago, u.id uid, u.nombre, u.cedula, COALESCE(NULLIF(l.nombre,''), l.username) operador FROM operaciones o "
        f"JOIN usuarios u ON u.id=o.idcliente LEFT JOIN facturas f ON f.id=o.nfactura "
        f"LEFT JOIN login l ON l.id=o.operador WHERE {where} ORDER BY {orden_sql}, o.id DESC LIMIT :lim OFFSET :off",
        lim=por_pag, off=(max(pagina_n, 1) - 1) * por_pag, **p)
    formas = _formas_pago()
    operadores = filas("SELECT id, CONCAT(COALESCE(NULLIF(nombre,''), username), IF(estado=1, '', ' (desactivado)')) username FROM login ORDER BY estado<>1, 2")
    pops = filas("SELECT id, nodo FROM server ORDER BY id")
    zonas = filas("SELECT id, zona FROM zonas ORDER BY zona")
    return pagina(request, "transacciones.html", zonas=zonas, zona=zona, hdesde=hdesde, hhasta=hhasta, lista=lista, tot=tot, total_filas=tot["n"], por_forma=por_forma, desde=desde,
                  hasta=hasta, forma=forma, operador=operador, pop=pop, formas=formas, operadores=operadores,
                  pops=pops, pagina_n=max(pagina_n, 1), por_pag=por_pag, paginas=(tot["n"] + por_pag - 1) // por_pag, dt=dt)


# ---------------- BCP ----------------
from fastapi import UploadFile  # noqa: E402
from fastapi.responses import JSONResponse, Response  # noqa: E402

from . import bcp as _bcp  # noqa: E402


# ---------------- SUNAT ----------------
import json as _json  # noqa: E402

from . import sunat as _sunat  # noqa: E402


@app.get("/sunat", response_class=HTMLResponse)
def sunat_inicio(request: Request, desde: str = "", hasta: str = "", tipo: int = 0, estado: str = "",
                 pagina_n: int = 1, ok: str = "", n: int = 15):
    hoy = date.today()
    desde = desde or hoy.replace(day=1).isoformat()
    hasta = hasta or ((hoy.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)).isoformat()
    cond, p = ["fe.fecha BETWEEN :d AND :h"], {"d": desde, "h": hasta}
    qq = (request.query_params.get("q") or "").strip()
    if qq:
        cond.append("(fe.razon LIKE :q OR fe.ruc LIKE :q OR fe.idfactura=:qi OR fe.data LIKE :q)")
        p.update(q=f"%{qq}%", qi=int(qq) if qq.isdigit() else -1)
    if tipo:
        cond.append("fe.tipodoc=:t")
        p["t"] = tipo
    if estado == "aceptado":
        cond.append("fe.aceptada_por_sunat=1")
    elif estado == "rechazado":
        cond.append("fe.aceptada_por_sunat<>1")
    where = " AND ".join(cond)
    tot = fila(f"SELECT COUNT(*) n, COALESCE(SUM(fe.total),0) monto, COALESCE(SUM(fe.iva),0) igv, "
               f"SUM(fe.aceptada_por_sunat<>1) rech FROM factura_electronica_peru fe WHERE {where}", **p)
    por_pag = n if n in (15, 25, 50, 100) else 15
    lista = filas(f"SELECT fe.id, fe.fecha, fe.tipodoc, fe.idfactura, fe.ruc, fe.razon, fe.iva, fe.total, fe.neto, "
                  f"fe.aceptada_por_sunat, fe.sunat_description, fe.sunat_note, fe.sunat_responsecode, fe.sunat_soap_error, fe.data, "
                  f"f.estado estado_pago FROM factura_electronica_peru fe LEFT JOIN facturas f ON f.id=fe.idfactura "
                  f"WHERE {where} ORDER BY fe.fecha DESC, fe.id DESC LIMIT :lim OFFSET :off",
                  lim=por_pag, off=(max(pagina_n, 1) - 1) * por_pag, **p)
    for x in lista:
        dat = x.pop("data") or ""
        m = re.search(r's:5:"serie";s:\d+:"([^"]+)";s:6:"numero";i:(\d+)', dat)
        x["numero"] = f"{m.group(1)}-{m.group(2)}" if m else ""
        m = re.search(r's:14:"enlace_del_pdf";s:\d+:"([^"]+)"', dat) or re.search(r's:6:"enlace";s:\d+:"([^"]+)"', dat)
        x["pdf"] = (m.group(1) + ("" if m.group(1).endswith(".pdf") else ".pdf")) if m else ""
        x["est"] = "ACEPTADO" if int(x["aceptada_por_sunat"] or 0) == 1 else ("RECHAZADO" if (x["sunat_soap_error"] or "").strip() or
                                                                             (x["sunat_responsecode"] or "") not in ("", "0", "None") else "PENDIENTE")
    pend = valor("SELECT COUNT(*) FROM facturas f JOIN tblavisouser a ON a.cliente=f.idcliente "
                 "WHERE f.estado='pagado' AND f.pago >= :d AND a.invoice_electronic=1 AND NOT EXISTS "
                 "(SELECT 1 FROM factura_electronica_peru fe WHERE fe.idfactura=f.id)", d=desde)
    desde_pend = (date.today() - timedelta(days=6)).isoformat()  # SUNAT acepta boletas hasta 7 días después
    pend_lista = _sunat.pendientes(desde_pend)
    cola = {r["estado"]: r["n"] for r in filas("SELECT estado, COUNT(*) n FROM iw_sunat_cola WHERE creado >= :d GROUP BY estado", d=desde_pend)}
    return pagina(request, "sunat.html", lista=lista, tot=tot, total_filas=tot["n"], desde=desde, hasta=hasta, tipo=tipo, q=qq,
                  estado=estado, pend=pend, pend_lista=pend_lista, desde_pend=desde_pend, cola=cola, aj=_sunat.ajustes(), etiquetas=_sunat.AJUSTES, ok=ok,
                  pagina_n=max(pagina_n, 1), por_pag=por_pag, paginas=(tot["n"] + por_pag - 1) // por_pag)


@app.post("/sunat/ajustes")
async def sunat_ajustes(request: Request):
    _sunat.guardar_ajustes(dict(await request.form()))
    return RedirectResponse("/ajustes/facturacion-electronica?ok=" + quote("Ajustes de facturación electrónica guardados"), status_code=303)


@app.get("/ajustes/facturacion-electronica", response_class=HTMLResponse)
def sunat_ajustes_ver(request: Request, ok: str = "", error: str = ""):
    """Ajustes > Facturación Electrónica: Ruta/Token Nubefact y series (antes estaban al pie de la lista de comprobantes)."""
    return pagina(request, "sunat_ajustes.html", aj=_sunat.ajustes(), etiquetas=_sunat.AJUSTES, ok=ok, error=error)


@app.post("/sunat/modo")
async def sunat_modo(request: Request):
    fm = await request.form()
    try:
        m = _sunat.cambiar_modo(fm.get("modo") or "")
    except ValueError as e:
        return RedirectResponse("/ajustes/facturacion-electronica?error=" + quote(str(e)), status_code=303)
    from . import crud
    crud.log(0, int(request.state.op["id"]), "Facturación electrónica: envío en " + ("PRODUCCIÓN" if m == "activo" else "SIMULACIÓN"))
    return RedirectResponse("/ajustes/facturacion-electronica?ok=" + quote("Envío en " + ("PRODUCCIÓN: los comprobantes se envían a SUNAT"
                            if m == "activo" else "SIMULACIÓN: no se envía nada a SUNAT")), status_code=303)


@app.post("/sunat/probar")
def sunat_probar():
    return JSONResponse(_sunat.probar())


@app.post("/sunat/consultar")
async def sunat_consultar(request: Request):
    f = await request.form()
    try:
        return JSONResponse({"estado": "ok", "data": _sunat.consultar(int(f.get("tipo") or 2), str(f.get("serie") or ""), int(f.get("numero") or 0))})
    except (_sunat.ErrorNubefact, ValueError) as e:
        return JSONResponse({"estado": "error", "salida": str(e)})


@app.post("/sunat/emitir-pendientes")
async def sunat_emitir_pendientes(request: Request):
    """Emite (o en simulación, arma) los comprobantes de los pagos que quedaron sin comprobante desde una fecha."""
    f = await request.form()
    try:
        desde = date.fromisoformat((f.get("desde") or "")[:10])
    except ValueError:
        return RedirectResponse("/sunat?ok=" + quote("Fecha no válida"), status_code=303)
    n = _sunat.emitir_pendientes(desde)
    crud.log(0, int(request.state.op["id"]), f"Facturación electrónica: emitir pendientes desde {desde} ({n} pagos, modo {_sunat.ajustes()['sunat_envio']})")
    return RedirectResponse("/sunat?ok=" + quote(f"Emitiendo {n} comprobante(s) pendiente(s) en segundo plano"
                                                  + (" (simulación: no se envían a SUNAT)" if _sunat.ajustes()["sunat_envio"] != "activo" else "")), status_code=303)


@app.get("/sunat/vista/{fid}", response_class=HTMLResponse)
def sunat_vista(request: Request, fid: int):
    try:
        p = _sunat.armar(fid)
    except ValueError as e:
        return pagina(request, "error.html", mensaje=str(e))
    real = fila("SELECT send_data FROM factura_electronica_peru WHERE idfactura=:i ORDER BY id DESC LIMIT 1", i=fid)
    return pagina(request, "sunat_vista.html", fid=fid, nuevo=_json.dumps(p, ensure_ascii=False, indent=2),
                  real=_json.dumps(_json.loads(real["send_data"]), ensure_ascii=False, indent=2)
                  if real and (real["send_data"] or "").startswith("{") else "")


# ---------------- Ciclo de facturación (simulación) ----------------

from . import ciclo as _ciclo  # noqa: E402


@app.get("/ciclo", response_class=HTMLResponse)
def ciclo_vista(request: Request, fecha: str = "", comparar: str = ""):
    hoy = date.today()
    try:
        f = date.fromisoformat(fecha) if fecha else None
    except ValueError:
        f = None
    if not f:  # próximo día de emisión (día de pago 1, 8 días antes)
        sig = (hoy.replace(day=1) + timedelta(days=32)).replace(day=1)
        f = sig - timedelta(days=8)
        if f < hoy:
            f = ((sig + timedelta(days=32)).replace(day=1)) - timedelta(days=8)
    nuevas = _ciclo.facturas_a_crear(f)
    corte = _ciclo.cortes(f)
    av = _ciclo.avisos(f)
    comp = None
    if comparar:
        try:
            dc = date.fromisoformat(comparar)
            comp = _ciclo.comparar_con_real(dc)
            comp["avisos_sim"] = _ciclo.avisos(dc, historico=True)
            comp["avisos_real"] = {x["m"]: x["n"] for x in filas(
                "SELECT CASE WHEN mensaje LIKE '%recibo de internet esta disponible%' THEN 'nueva_factura' "
                "WHEN mensaje LIKE '%saldo pendiente%' THEN 'recordatorio' ELSE 'otros' END m, COUNT(*) n "
                "FROM smsmensajes WHERE DATE(enviado)=:d GROUP BY m", d=dc)}
            comp["sms_error"] = valor("SELECT COUNT(*) FROM smsmensajes WHERE DATE(enviado)=:d AND stado='error'", d=dc)
        except ValueError:
            comp = None
    return pagina(request, "ciclo.html", fecha=f.isoformat(), nuevas=nuevas, corte=corte, comparar=comparar, av=av,
                  comp=comp, total_nuevas=sum(x["total"] for x in nuevas),
                  deuda_corte=sum(x["deuda"] for x in corte))





from . import ajustes as _ajustes, clientes as _clientes, finanzas as _finanzas, red as _red, servicios as _servicios  # noqa: E402
from . import otros as _otros, plantillas as _plantillas, tareas as _tareas  # noqa: E402

app.include_router(_red.r)
from . import proteger as _proteger  # noqa: E402
app.include_router(_proteger.r)
from . import reparar as _reparar  # noqa: E402
app.include_router(_reparar.r)
from . import router_usuarios as _router_usuarios  # noqa: E402
app.include_router(_router_usuarios.r)
app.include_router(_plantillas.r)
app.include_router(_tareas.r)
app.include_router(_otros.r)
app.include_router(_servicios.r)
app.include_router(_finanzas.r)
app.include_router(_clientes.r)
app.include_router(_ajustes.r)
from . import secretos as _secretos  # noqa: E402
app.include_router(_secretos.r)
from . import temas_usuarios as _temas_usuarios  # noqa: E402
app.include_router(_temas_usuarios.r)
from . import automatico_web as _automatico_web  # noqa: E402
app.include_router(_automatico_web.r)
from . import api_doc as _api_doc  # noqa: E402
app.include_router(_api_doc.r)
from . import radius_mk as _radius_mk  # noqa: E402
app.include_router(_radius_mk.r)
from . import promociones as _promociones  # noqa: E402
app.include_router(_promociones.r)
from . import olt as _olt  # noqa: E402
app.include_router(_olt.r)
from . import olt_cat as _olt_cat  # noqa: E402
app.include_router(_olt_cat.r)
from . import carros as _carros  # noqa: E402
app.include_router(_carros.r)
from . import crm as _crm  # noqa: E402
app.include_router(_crm.r)
@app.api_route("/crm", methods=["GET", "POST"])
@app.api_route("/crm/{resto:path}", methods=["GET", "POST"])
def _crm_a_erp(request: Request, resto: str = ""):
    """El CRM pasó a llamarse ERP (/erp): las direcciones y marcadores viejos siguen funcionando."""
    q = request.url.query
    return RedirectResponse("/erp" + (f"/{resto}" if resto else "") + (f"?{q}" if q else ""), status_code=307 if request.method == "POST" else 301)


from . import rrhh as _rrhh  # noqa: E402
app.include_router(_rrhh.r)
from . import ventas_campo as _ventas_campo  # noqa: E402
app.include_router(_ventas_campo.r)
from . import accesos as _accesos_r  # noqa: E402
app.include_router(_accesos_r.r)
from . import tecnico as _tecnico  # noqa: E402
app.include_router(_tecnico.r)
from . import organizacion as _organizacion  # noqa: E402
app.include_router(_organizacion.r)
from . import metas as _metas  # noqa: E402
app.include_router(_metas.r)
from . import planta as _planta  # noqa: E402
app.include_router(_planta.r)
from . import ordenes as _ordenes  # noqa: E402
app.include_router(_ordenes.r)
from . import fotos as _fotos  # noqa: E402
app.include_router(_fotos.r)
from . import planilla as _planilla  # noqa: E402
app.include_router(_planilla.r)
from . import cuenta as _cuenta  # noqa: E402
app.include_router(_cuenta.r)
from . import api as _api  # noqa: E402
app.include_router(_api.r)
from . import exportar as _exportar  # noqa: E402
app.include_router(_exportar.r)
from . import diseno as _diseno, portal as _portal  # noqa: E402
app.include_router(_diseno.r)
app.include_router(_portal.r)
from . import recuperar as _recuperar  # noqa: E402
app.include_router(_recuperar.r)
from . import bcp_web as _bcp_web  # noqa: E402
app.include_router(_bcp_web.r)
from . import actualizar as _actualizar  # noqa: E402
app.include_router(_actualizar.r)
from . import trazas as _trazas  # noqa: E402
app.include_router(_trazas.r)
from . import blacklist as _blacklist  # noqa: E402
app.include_router(_blacklist.r)
from . import vendedores as _vendedores  # noqa: E402
app.include_router(_vendedores.r)
from . import inventario as _inventario  # noqa: E402
app.include_router(_inventario.r)
from . import kardex as _kardex  # noqa: E402
app.include_router(_kardex.r)

from . import sms_masivo as _sms_masivo  # noqa: E402
app.include_router(_sms_masivo.r)

from . import tesoreria as _tesoreria  # noqa: E402
app.include_router(_tesoreria.r)

from . import recojo as _recojo  # noqa: E402
app.include_router(_recojo.r)

from . import reportes as _reportes  # noqa: E402
app.include_router(_reportes.r)

from . import alertas as _alertas  # noqa: E402
app.include_router(_alertas.r)
from . import rendimiento as _rendimiento  # noqa: E402
app.include_router(_rendimiento.r)
from . import rrhh_panel as _rrhh_panel  # noqa: E402
app.include_router(_rrhh_panel.r)
from . import rrhh_docs as _rrhh_docs  # noqa: E402
app.include_router(_rrhh_docs.r)
from . import trabajos_alm as _trabajos_alm  # noqa: E402
app.include_router(_trabajos_alm.r)
from . import traza_serie as _traza_serie  # noqa: E402
app.include_router(_traza_serie.r)
from . import comisiones as _comisiones  # noqa: E402
app.include_router(_comisiones.r)
from . import corporativo as _corporativo  # noqa: E402
app.include_router(_corporativo.r)
from . import proformas as _proformas  # noqa: E402
app.include_router(_proformas.r)
from . import contratos as _contratos  # noqa: E402
app.include_router(_contratos.r)
from . import actas as _actas  # noqa: E402
app.include_router(_actas.r)
from . import mensajeria_cfg as _mensajeria_cfg  # noqa: E402
app.include_router(_mensajeria_cfg.r)
from . import mensajes_enviados as _mensajes_enviados  # noqa: E402
app.include_router(_mensajes_enviados.r)
from . import roles_permisos as _roles_permisos  # noqa: E402
app.include_router(_roles_permisos.r)
from . import importar_clientes as _importar_clientes  # noqa: E402
app.include_router(_importar_clientes.r)
