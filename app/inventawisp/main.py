"""InventaWISP: aplicación web."""
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import seguridad
from .db import fila, filas, valor

BASE = Path(__file__).parent
app = FastAPI(title="InventaWISP", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
plantillas = Jinja2Templates(directory=BASE / "templates")


def soles(v) -> str:
    return "S/ {:,.2f}".format(float(v or 0))


def fecha(v) -> str:
    if not v or str(v).startswith("0000"):
        return ""
    return v.strftime("%d/%m/%Y") if hasattr(v, "strftime") else str(v)


plantillas.env.filters["soles"] = soles
plantillas.env.filters["fecha"] = fecha

PUBLICAS = ("/login", "/static", "/salud")


@app.on_event("startup")
def _inicio() -> None:
    seguridad.preparar_tablas()


@app.middleware("http")
async def _sesion(request: Request, call_next):
    request.state.op = seguridad.leer_cookie(request.cookies.get(seguridad.COOKIE))
    if not request.state.op and not request.url.path.startswith(PUBLICAS):
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


def pagina(request: Request, nombre: str, **ctx) -> HTMLResponse:
    return plantillas.TemplateResponse(request, nombre, {"op": request.state.op, **ctx})


@app.get("/salud")
def salud():
    return {"ok": True, "clientes": valor("SELECT COUNT(*) FROM usuarios")}


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return pagina(request, "login.html", error=None)


@app.post("/login")
def login(request: Request, usuario: str = Form(...), clave: str = Form(...)):
    op = seguridad.autenticar(usuario, clave)
    if not op:
        return pagina(request, "login.html", error="Usuario o contraseña incorrectos")
    r = RedirectResponse("/", status_code=303)
    r.set_cookie(seguridad.COOKIE, seguridad.crear_cookie(op), httponly=True, samesite="lax",
                 max_age=seguridad.DURACION)
    return r


@app.get("/salir")
def salir():
    r = RedirectResponse("/login", status_code=303)
    r.delete_cookie(seguridad.COOKIE)
    return r


@app.get("/", response_class=HTMLResponse)
def inicio(request: Request):
    hoy = date.today()
    mes = hoy.replace(day=1)
    estados = {r["estado"]: r["n"] for r in filas("SELECT estado, COUNT(*) n FROM usuarios GROUP BY estado")}
    resumen = {
        "estados": estados,
        "no_pagadas": fila("SELECT COUNT(*) n, COALESCE(SUM(total),0) monto FROM facturas WHERE estado='No pagado'"),
        "vencidas": valor("SELECT COUNT(*) FROM facturas WHERE estado='No pagado' AND vencimiento < CURDATE()"),
        "cobrado_hoy": valor("SELECT COALESCE(SUM(cobrado),0) FROM operaciones WHERE DATE(fecha_pago)=CURDATE()"),
        "cobrado_mes": fila("SELECT COUNT(*) n, COALESCE(SUM(cobrado),0) monto FROM operaciones WHERE fecha_pago >= :m", m=mes),
    }
    por_pop = filas(
        "SELECT sv.nodo, COUNT(*) total, SUM(u.estado='ACTIVO') activos, SUM(u.estado='SUSPENDIDO') suspendidos "
        "FROM usuarios u JOIN tblservicios s ON s.idcliente=u.id JOIN server sv ON sv.id=s.nodo "
        "WHERE u.estado<>'RETIRADO' GROUP BY sv.nodo ORDER BY total DESC"
    )
    ultimos = filas(
        "SELECT o.fecha_pago, o.cobrado, o.forma_pago, u.id, u.nombre FROM operaciones o "
        "JOIN usuarios u ON u.id=o.idcliente ORDER BY o.id DESC LIMIT 10"
    )
    return pagina(request, "inicio.html", r=resumen, por_pop=por_pop, ultimos=ultimos)


@app.get("/clientes", response_class=HTMLResponse)
def clientes(request: Request, q: str = "", estado: str = "", pagina_n: int = 1):
    cond, p = ["1=1"], {}
    if q:
        cond.append("(u.nombre LIKE :q OR u.cedula LIKE :q OR u.id = :qi OR s.pppuser LIKE :q)")
        p.update(q=f"%{q}%", qi=int(q) if q.isdigit() else -1)
    if estado:
        cond.append("u.estado = :e")
        p["e"] = estado
    where = " AND ".join(cond)
    total = valor(f"SELECT COUNT(DISTINCT u.id) FROM usuarios u LEFT JOIN tblservicios s ON s.idcliente=u.id WHERE {where}", **p)
    por_pag = 50
    lista = filas(
        f"SELECT u.id, u.nombre, u.cedula, u.estado, u.movil, "
        f" GROUP_CONCAT(DISTINCT pf.plan SEPARATOR ', ') planes, GROUP_CONCAT(DISTINCT sv.nodo) pops, "
        f" (SELECT COALESCE(SUM(f.total),0) FROM facturas f WHERE f.idcliente=u.id AND f.estado='No pagado') deuda "
        f"FROM usuarios u LEFT JOIN tblservicios s ON s.idcliente=u.id "
        f"LEFT JOIN perfiles pf ON pf.id=s.idperfil LEFT JOIN server sv ON sv.id=s.nodo "
        f"WHERE {where} GROUP BY u.id ORDER BY u.nombre LIMIT :lim OFFSET :off",
        lim=por_pag, off=(max(pagina_n, 1) - 1) * por_pag, **p,
    )
    return pagina(request, "clientes.html", lista=lista, total=total, q=q, estado=estado,
                  pagina_n=max(pagina_n, 1), paginas=(total + por_pag - 1) // por_pag)


@app.get("/clientes/{cid}", response_class=HTMLResponse)
def cliente(request: Request, cid: int):
    c = fila("SELECT * FROM usuarios WHERE id=:i", i=cid)
    if not c:
        return pagina(request, "error.html", mensaje="Cliente no encontrado")
    cobro = fila("SELECT * FROM tblavisouser WHERE cliente=:i", i=cid)
    servicios = filas(
        "SELECT s.id, s.pppuser, s.ip, s.instalado, s.costo, s.direccion, pf.plan, pf.velocidad, sv.nodo "
        "FROM tblservicios s LEFT JOIN perfiles pf ON pf.id=s.idperfil LEFT JOIN server sv ON sv.id=s.nodo "
        "WHERE s.idcliente=:i", i=cid)
    facturas = filas(
        "SELECT id, legal, emitido, vencimiento, pago, total, cobrado, estado, forma FROM facturas "
        "WHERE idcliente=:i ORDER BY id DESC LIMIT 36", i=cid)
    pagos = filas(
        "SELECT fecha_pago, nfactura, cobrado, forma_pago, transaccion FROM operaciones "
        "WHERE idcliente=:i ORDER BY id DESC LIMIT 24", i=cid)
    deuda = valor("SELECT COALESCE(SUM(total),0) FROM facturas WHERE idcliente=:i AND estado='No pagado'", i=cid)
    return pagina(request, "cliente.html", c=c, cobro=cobro, servicios=servicios, facturas=facturas,
                  pagos=pagos, deuda=deuda)


@app.get("/facturas", response_class=HTMLResponse)
def facturas(request: Request, estado: str = "No pagado", pop: int = 0, desde: str = "", hasta: str = "",
             pagina_n: int = 1):
    cond, p = ["1=1"], {}
    if estado:
        cond.append("f.estado = :e")
        p["e"] = estado
    if pop:
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=f.idcliente AND s.nodo=:pop)")
        p["pop"] = pop
    if desde:
        cond.append("f.emitido >= :d")
        p["d"] = desde
    if hasta:
        cond.append("f.emitido <= :h")
        p["h"] = hasta
    where = " AND ".join(cond)
    tot = fila(f"SELECT COUNT(*) n, COALESCE(SUM(f.total),0) monto FROM facturas f WHERE {where}", **p)
    por_pag = 50
    lista = filas(
        f"SELECT f.id, f.legal, f.emitido, f.vencimiento, f.pago, f.total, f.estado, f.forma, u.id uid, u.nombre "
        f"FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE {where} "
        f"ORDER BY f.id DESC LIMIT :lim OFFSET :off",
        lim=por_pag, off=(max(pagina_n, 1) - 1) * por_pag, **p)
    pops = filas("SELECT id, nodo FROM server ORDER BY nodo")
    return pagina(request, "facturas.html", lista=lista, tot=tot, estado=estado, pop=pop, pops=pops,
                  desde=desde, hasta=hasta, pagina_n=max(pagina_n, 1),
                  paginas=(tot["n"] + por_pag - 1) // por_pag)


@app.get("/facturas/{fid}", response_class=HTMLResponse)
def factura(request: Request, fid: int):
    f = fila("SELECT f.*, u.nombre, u.cedula, u.direccion_principal FROM facturas f "
             "JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=fid)
    if not f:
        return pagina(request, "error.html", mensaje="Factura no encontrada")
    items = filas("SELECT descripcion, cantidad, impuesto, montodescuento FROM facturaitems WHERE idfactura=:i", i=fid)
    pagos = filas("SELECT fecha_pago, cobrado, forma_pago, transaccion FROM operaciones WHERE nfactura=:i", i=fid)
    sunat = fila("SELECT tipodoc, ruc, razon, total, aceptada_por_sunat, sunat_description, fecha "
                 "FROM factura_electronica_peru WHERE idfactura=:i ORDER BY id DESC LIMIT 1", i=fid)
    return pagina(request, "factura.html", f=f, items=items, pagos=pagos, sunat=sunat)
