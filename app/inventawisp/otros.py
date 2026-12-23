"""Almacén, Tickets y Mensajería, con las mismas pantallas de MikroWISP."""
import html as _html
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


def _op(request):
    return int(request.state.op["id"])


# ================================================================ ALMACÉN
TIPOS_PROD = [("producto", "Producto (con serie/MAC)"), ("accesorio", "Accesorio"), ("otro", "Servicio / otro")]
MEDIDAS = [("unidades", "Unidades"), ("metros", "Metros"), ("kg", "Kilogramos"), ("litros", "Litros"), ("cajas", "Cajas"), ("rollos", "Rollos")]


def _g_tipo(nuevo: bool):
    """Ventana «Editar Categoría» de MikroWISP (etiquetas arriba)."""
    return [("", ([Campo("tipo", "Categoría", "select", TIPOS_PROD, requerido=True)] if nuevo else []) + [
        Campo("producto", "Nombre Producto", requerido=True), Campo("impuesto", "Valor Impuesto (%)", "numero", requerido=True),
        Campo("clave_invoice", "Clave/Código SAT,SUNAT,etc", nota="*Esto código es utilizado para Facturación Electrónica"),
        Campo("medida", "Unidad de medida", "select", MEDIDAS),
        Campo("descripcion", "Descripción", "area", tip="* Texto para factura")])]
G_PROV = [("", [Campo("proveedor", "Proveedor", requerido=True, placeholder="Sytem SAC"), Campo("mail", "Email", "correo"),
                         Campo("telefono", "Teléfono"), Campo("direccion", "Dirección", "area")])]


def _g_prod():
    cats = [(str(x["id"]), x["producto"]) for x in filas("SELECT id, producto FROM productos WHERE tipo='producto' ORDER BY producto")]
    provs = [("0", "Ninguno")] + [(str(x["id"]), x["proveedor"]) for x in filas("SELECT id, proveedor FROM proveedores ORDER BY proveedor")]
    return [("", [Campo("productoid", "Categoría", "select", [("", "Seleccionar categoría")] + cats, requerido=True),
                  Campo("idproveedor", "Proveedor", "select", provs, requerido=True),
                  Campo("costo", "Precio de Venta o Alquiler", "numero", placeholder="Precio de venta", requerido=True),
                  Campo("mac_producto", "Nº Mac", placeholder="00:23:12:34:12:10"),
                  Campo("serial_producto", "Nº Serial /código", placeholder="SN983763527137")])]


def _g_acc(nuevo: bool = True):
    cats = [(str(x["id"]), x["producto"]) for x in filas("SELECT id, producto FROM productos WHERE tipo='accesorio' ORDER BY producto")]
    provs = [("0", "Ninguno")] + [(str(x["id"]), x["proveedor"]) for x in filas("SELECT id, proveedor FROM proveedores ORDER BY proveedor")]
    return [("", ([Campo("productoid", "Categoría", "select", [("", "Seleccionar categoría")] + cats, requerido=True)] if nuevo else []) + [
                  Campo("costo", "Precio Unitario", "numero", placeholder="Precio de venta", requerido=True),
                  Campo("cantidad", "Unidades o Metros", "numero", requerido=True, placeholder="10")])]


@r.get("/almacen/tipos")
def tipos(request: Request):
    lista = filas("SELECT p.id, p.producto, p.descripcion, p.tipo, p.impuesto, "
                  "(SELECT CASE WHEN p.tipo='accesorio' THEN COALESCE(SUM(a.cantidad),0) ELSE COUNT(*) END FROM almacen a WHERE a.productoid=p.id "
                  "AND a.estado='disponible') disponibles FROM productos p WHERE p.tipo<>'otro' ORDER BY p.id DESC")
    for x in lista:
        n = int(x["disponibles"] or 0)
        x["disp"] = f'<span class="badge b-teal" style="font-size:9px">{n} {"unidades" if n else "Unidades"}</span>'
        x["imp"] = f'{float(x["impuesto"] or 0):.2f}'
    return _pagina(request, "lista.html", titulo="Tipos de productos (MikroWISP: equipos, accesorios y conceptos de factura)", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("producto", "Producto", ""), ("descripcion", "Descripción", ""), ("tipo", "Tipo", ""),
                             ("imp", "Impuesto (%)", "c"), ("disp", "Disponibles", "html")],
                   url_nuevo="/almacen/tipos/nuevo", url_editar="/almacen/tipos/{id}", url_eliminar="/almacen/tipos/{id}/eliminar", modal_tam="md", modal_tam_editar="sm")


@r.get("/almacen/proveedores")
def proveedores(request: Request):
    lista = filas("SELECT id, proveedor, mail, telefono, direccion FROM proveedores ORDER BY id")
    return _pagina(request, "lista.html", titulo="Lista de Proveedores", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("proveedor", "Proveedor", "link"), ("mail", "Email", ""), ("telefono", "Teléfono", ""),
                             ("direccion", "Dirección", "")],
                   url_nuevo="/almacen/proveedores/nuevo", url_editar="/almacen/proveedores/{id}", url_eliminar="/almacen/proveedores/{id}/eliminar", modal_tam_editar="sm",
                   antes=_pasos_alm("proveedores"))


def _pasos_alm(paso: str) -> str:
    from .inventario import _pasos
    from .main import plantillas
    return ('<div class="panel" style="margin-bottom:14px"><div class="panel-cuerpo" style="padding-bottom:4px">'
            + plantillas.env.get_template("_alm_pasos.html").render(pasos=_pasos(paso)) + '</div></div>')


@r.get("/almacen")
def productos(request: Request, estado: str = "", cat: int = 0):
    cond, p = ["a.catid<>'accesorio'"], {}
    if estado:
        cond.append("a.estado=:e"); p["e"] = estado
    if cat:
        cond.append("a.productoid=:c"); p["c"] = cat
    lista = filas(f"SELECT a.id, pr.producto, pv.proveedor, a.serial_producto, a.mac_producto, a.costo, a.estado, u.nombre cliente, "
                  f"a.fecha_ingreso, a.fecha_salida FROM almacen a LEFT JOIN productos pr ON pr.id=a.productoid "
                  f"LEFT JOIN proveedores pv ON pv.id=a.idproveedor LEFT JOIN usuarios u ON u.id=a.userid WHERE {' AND '.join(cond)} "
                  f"ORDER BY a.id DESC LIMIT 500", **p)
    for x in lista:
        x["estado_color"] = {"disponible": "#43a047", "comodato": "#2f6fd6"}.get(x["estado"], "#b6c2c9")
        x["estado"] = (x["estado"] or "").upper()
    cats = filas("SELECT id, producto FROM productos WHERE tipo='producto' ORDER BY producto")
    acc = filas("SELECT a.id, pr.producto, a.costo, a.cantidad FROM almacen a LEFT JOIN productos pr ON pr.id=a.productoid "
                "WHERE a.catid='accesorio' ORDER BY a.id DESC")
    return _pagina(request, "almacen.html", lista=lista, acc=acc, cats=cats, estado=estado, cat=cat)


def _crud(ruta, tabla, grupos_fn, volver, extra=None, titulos=None, apilado=False):
    import inspect
    _gf = grupos_fn if inspect.signature(grupos_fn).parameters else (lambda _n: grupos_fn())
    @r.get(f"{ruta}/nuevo")
    @r.get(f"{ruta}/{{iid:int}}")
    def _f(request: Request, iid: int = 0):
        v = fila(f"SELECT * FROM {tabla} WHERE id=:i", i=iid) if iid else {"fecha_ingreso": datetime.now().date().isoformat(), "cantidad": 1,
                                                                            "medida": "unidades", "impuesto": "0.00"}
        g = _gf(not iid)
        tit = (titulos[1] if iid else titulos[0]) if titulos else g[0][0]
        return _pagina(request, "form.html", titulo=tit, grupos=g, valores=v or {}, volver=volver,
                       **({"apilado": True, "pie_azul": True, "boton": "Guardar" if iid else "Registrar"} if apilado else {}))

    @r.post(f"{ruta}/nuevo")
    @r.post(f"{ruta}/{{iid:int}}")
    async def _g(request: Request, iid: int = 0):
        try:
            d = crud.valores_form([c for _, cs in _gf(not iid) for c in cs], await request.form())
            if tabla == "almacen" and d.get("productoid"):
                d["catid"] = valor("SELECT tipo FROM productos WHERE id=:i", i=d.get("productoid") or 0) or "producto"
            if tabla == "almacen" and not iid:
                d.setdefault("cantidad", 1)
                d.setdefault("fecha_ingreso", datetime.now().date().isoformat())
                d.setdefault("estado", "disponible")
                d.setdefault("userid", 0)
            crud.guardar(tabla, "id", iid, d if iid else crud.completar(tabla, {**d, **(extra or {})}))
        except Exception as e:  # noqa: BLE001
            return _ir(f"{ruta}/{iid or 'nuevo'}", error=str(e))
        return _ir(volver, ok="Guardado")

    @r.post(f"{ruta}/{{iid:int}}/eliminar")
    def _e(iid: int):
        crud.eliminar(tabla, "id", iid)
        return _ir(volver, ok="Eliminado")


_crud("/almacen/tipos", "productos", _g_tipo, "/almacen/tipos", titulos=("Nueva categoría", "Editar Categoría"), apilado=True)
_crud("/almacen/proveedores", "proveedores", lambda: G_PROV, "/almacen/proveedores", titulos=("Nuevo proveedor", "Editar Proveedor"), apilado=True)
_crud("/almacen/accesorios", "almacen", _g_acc, "/almacen", extra={"estado": "disponible", "userid": 0}, titulos=("Nuevo Accesorio", "Editar Accesorio"), apilado=True)
_crud("/almacen", "almacen", _g_prod, "/almacen", titulos=("Nuevo Producto", "Editar Producto"), apilado=True)


# ================================================================ TICKETS
EST_T = {"open": ("abierto", "Ticket Abiertos"), "answered": ("respondido", "Ticket Contestados"), "close": ("cerrado", "Ticket Cerrados")}


def _hace(v) -> str:
    """«Hace 17 Horas» como la columna Última rspta. de MikroWISP."""
    if not v or not hasattr(v, "year"):
        return ""
    s_ = int((datetime.now() - v).total_seconds())
    for seg, uno, varios in ((86400 * 365, "Año", "Años"), (86400 * 30, "Mes", "Meses"), (86400, "Día", "Días"), (3600, "Hora", "Horas"), (60, "Minuto", "Minutos")):
        if s_ >= seg:
            n = s_ // seg
            return f"Hace {n} {uno if n == 1 else varios}"
    return "Hace un momento"


@r.get("/tickets")
def tickets(request: Request, action: str = "open", dp: int = 0, mios: int = 0, desde: str = "", hasta: str = ""):
    est, titulo = EST_T.get(action, EST_T["open"])
    from datetime import date as _date, timedelta as _td
    hoy = _date.today()
    desde = desde or hoy.replace(day=1).isoformat()  # como MikroWISP: por defecto el mes actual
    hasta = hasta or ((hoy.replace(day=1) + _td(days=32)).replace(day=1) - _td(days=1)).isoformat()
    cond, p = ["s.estado=:e", "s.fecha_soporte >= :fd", "s.fecha_soporte < DATE_ADD(:fh, INTERVAL 1 DAY)"], {"e": est, "fd": desde, "fh": hasta}
    if dp:
        cond.append("s.dp=:dp"); p["dp"] = dp
    if mios:
        cond.append("s.idsoporte=:op"); p["op"] = request.state.op["id"]
    from . import acceso as _acc
    if _acc.routers_de(request.state.op):  # «Permisos Router»: solo tickets de clientes de sus routers (y los sin cliente)
        cond.append(_acc.sql_routers(request.state.op, "s.idcliente", sin_cliente_ok=True))  # Mis Tickets = asignados a mí (técnico)
    lista = filas(f"SELECT s.id, d.dp departamento, d.color, u.nombre remitente, u.id uid, s.asunto, COALESCE(NULLIF(lt.nombre,''), 'No asignado') tecnico, s.fecha_soporte fecha, "
                  f"s.fechavisita, s.turno, s.estado, s.prioridad, s.fecha_cerrado, u.direccion_principal direccion, u.movil, u.telefono, "
                  f"(SELECT sv.coordenadas FROM tblservicios sv WHERE sv.idcliente=u.id AND sv.coordenadas<>'' LIMIT 1) coordenadas, "
                  f"z.zona ubicacion, s.operador abierto_por, s.lastdate ultima FROM soporte s LEFT JOIN departamentos d ON d.id=s.dp "
                  f"LEFT JOIN login lt ON lt.id=s.idsoporte "
                  f"LEFT JOIN usuarios u ON u.id=s.idcliente LEFT JOIN tblavisouser a ON a.cliente=u.id LEFT JOIN zonas z ON z.id=a.zona "
                  f"WHERE {' AND '.join(cond)} ORDER BY s.id DESC LIMIT 5000", **p)
    for x in lista:
        col = x["color"] or "#e05545"
        x["dep"] = f'<span class="lbl-o" style="color:{col};border-color:{col}">{_html.escape(x["departamento"] or "")}</span>'
        x["rem"] = _html.escape(x["remitente"] or "")
        x["n"] = f'{int(x["id"]):07d}'
        x["tec"] = f'<small>{_html.escape(x["tecnico"])}</small>'
        x["fecha_txt"] = x["fecha"].strftime("%d/%m/%Y %I:%M:%S %p").lower() if hasattr(x["fecha"], "strftime") else (x["fecha"] or "")
        x["ultima_txt"] = _hace(x["ultima"])
        fv = str(x["fechavisita"] or "")
        x["visita"] = "" if not fv or fv.startswith("0000") else f'{fv} {x["turno"] or ""}'.strip()
        fc = str(x["fecha_cerrado"] or "")
        x["cerrado"] = "" if not fc or fc.startswith("0000") else fc
        e = (x["estado"] or "").lower()
        x["est"] = f'<span class="badge {"b-naranja" if e == "abierto" else ("b-azul" if e == "respondido" else "b-gris")}" style="font-size:9px">{e.upper()}</span>'
        pr = str(x["prioridad"] or "").lower()
        x["prio"] = {"1": "Baja", "2": "Media", "3": "Alta"}.get(pr, pr if pr not in ("0", "") else "")
    dps = filas("SELECT id, dp FROM departamentos ORDER BY id")
    barra = (f'<form class="tk-fl" onchange="this.submit()" style="display:flex;gap:6px;margin:0"><input type="hidden" name="action" value="{action}">'
             f'<select class="f" name="mios"><option value="0">Todos Ticket</option><option value="1" {"selected" if mios else ""}>Mis Tickets</option></select>'
             f'<select class="f" name="dp"><option value="0">Todos departamento</option>' +
             "".join(f'<option value="{x["id"]}" {"selected" if x["id"] == dp else ""}>{x["dp"]}</option>' for x in dps) + "</select>"
             f'<span class="grupo"><input class="f" type="date" name="desde" value="{desde}"><span class="al">al</span>'
             f'<input class="f" type="date" name="hasta" value="{hasta}"></span></form>')
    return _pagina(request, "lista.html", titulo=f"Lista de {titulo}", pk="id", filas=lista, barra=barra, encabezado=titulo,
                   miga='<a href="/">Inicio</a> / <a href="/tickets">soporte</a>',
                   columnas=[("n", "Nº", ""), ("dep", "Departamento", "html"), ("rem", "Remitente", "html"), ("asunto", "Asunto", ""),
                             ("tec", "Técnico", "html"), ("fecha_txt", "Fecha", ""), ("visita", "Fecha visita", ""), ("coordenadas", "Coordenadas", ""),
                             ("est", "Estado", "html"), ("prio", "Prioridad", ""), ("ubicacion", "Ubicación", ""), ("direccion", "Dirección", ""),
                             ("movil", "Movil", ""), ("telefono", "Teléfono", ""), ("cerrado", "F. Cerrado", ""),
                             ("abierto_por", "Abierto por", ""), ("ultima_txt", "Última Rspta.", "")],
                   ocultas=["visita", "coordenadas", "est", "prio", "direccion", "movil", "telefono", "cerrado"],
                   url_nuevo="/tickets/nuevo", modal_tam="lg", pie=_VISTA_PREVIA_JS,
                   acciones=[{"post": "/tickets/{id}/eliminar", "titulo": "Eliminar", "icono": "fa-regular fa-trash-can",
                              "confirma": "¿Eliminar este ticket y todas sus respuestas?"},
                             {"url": "/tickets/{id}", "titulo": "Editar ticket", "icono": "fa-regular fa-pen-to-square"},
                             {"js": "tkVista({id})", "titulo": "Vista previa", "icono": "fa-regular fa-eye"}] +
                            ([{"post": "/tickets/{id}/cerrar", "titulo": "Cerrar ticket", "icono": "fa-solid fa-circle-xmark", "confirma": "¿Cerrar este ticket?"}]
                             if action != "close" else []))


_VISTA_PREVIA_JS = """<div id="tk-vp" class="tk-vp" hidden><div class="tk-vp-h">Vista Previa<a href="javascript:;" onclick="this.closest('.tk-vp').hidden=true">&times;</a></div><div class="tk-vp-b"></div></div>
<style>.tk-vp{position:fixed;top:70px;right:24px;width:420px;max-height:75vh;overflow:auto;background:#fff;border:1px solid #d5d9de;box-shadow:0 10px 30px rgba(0,0,0,.2);z-index:80;border-radius:3px}
.tk-vp-h{display:flex;justify-content:space-between;padding:8px 12px;color:#2f6fd6;font-size:12px;border-bottom:1px solid #eee}.tk-vp-h a{color:#555;font-size:18px}.tk-vp-b{padding:12px}
.tk-vp-b h2{font-size:20px;font-weight:400;margin:0 0 12px}.tk-vp-b h2 small{font-size:12px;color:#707478}.vp-m{display:flex;gap:12px;background:#f5f9ff;border:1px solid #e3e8ef;padding:12px;margin-bottom:10px}
.vp-av{text-align:center;flex:none;font-size:11px;font-weight:700}.vp-av span{display:flex;width:54px;height:54px;border-radius:50%;background:#4a90d9;color:#fff;font-size:22px;align-items:center;justify-content:center;margin-bottom:4px}
.vp-m b.n{color:#2f6fd6}.vp-m small{color:#2f6fd6}</style>
<script>async function tkVista(id){const p=document.getElementById('tk-vp');p.hidden=false;p.querySelector('.tk-vp-b').innerHTML='Cargando…';
p.querySelector('.tk-vp-b').innerHTML=await (await fetch('/tickets/'+id+'/vista')).text()}</script>"""


@r.get("/tickets/{tid:int}/vista")
def ticket_vista(tid: int):
    """Vista previa (panel lateral como MikroWISP): título y mensajes del ticket."""
    from fastapi.responses import HTMLResponse
    s = fila("SELECT id, asunto FROM soporte WHERE id=:i", i=tid)
    if not s:
        return HTMLResponse("Ticket no encontrado")
    msgs = filas("SELECT t.fecha_hora, t.contenido, t.state, t.nota, IF(t.state=1, COALESCE(NULLIF(l.nombre,''), l.username, 'Empleado'), u.nombre) autor "
                 "FROM ticket t LEFT JOIN login l ON l.id=t.idtecnico LEFT JOIN soporte so ON so.id=t.idticket LEFT JOIN usuarios u ON u.id=so.idcliente "
                 "WHERE t.idticket=:i ORDER BY t.id DESC", i=tid)
    h = f'<h2>Ticket #{int(s["id"]):07d} - <small>{_html.escape(s["asunto"] or "")}</small></h2>'
    for m in msgs:
        ini = "".join(w[0] for w in (m["autor"] or "?").split()[:2]).upper()
        f_ = m["fecha_hora"].strftime("%d/%m/%Y %I:%M:%S %p").lower() if hasattr(m["fecha_hora"], "strftime") else ""
        h += (f'<div class="vp-m"><div class="vp-av"><span>{_html.escape(ini)}</span>{"Empleado" if int(m["state"] or 0) else "Cliente"}</div>'
              f'<div><b class="n">{_html.escape(m["autor"] or "")}</b> <small>{f_}</small><div style="margin-top:6px">{_html.unescape(m["contenido"] or "")}</div></div></div>')
    return HTMLResponse(h)


@r.get("/tickets/{tid:int}")
def ticket_ver(request: Request, tid: int):
    s = fila("SELECT s.*, d.dp departamento, u.nombre cliente, u.estado cestado, u.direccion_principal, u.movil, u.telefono, "
             "COALESCE(NULLIF(lt.nombre,''), 'No asignado') tecnico FROM soporte s LEFT JOIN departamentos d ON d.id=s.dp "
             "LEFT JOIN usuarios u ON u.id=s.idcliente LEFT JOIN login lt ON lt.id=s.idsoporte WHERE s.id=:i", i=tid)
    if not s:
        return _ir("/tickets", error="Ticket no encontrado")
    msgs = filas("SELECT t.id, t.fecha_hora, t.contenido, t.nota, t.state, t.adjunto, "
                 "IF(t.state=1, COALESCE(NULLIF(l.nombre,''), l.username, 'Empleado'), u.nombre) autor FROM ticket t "
                 "LEFT JOIN login l ON l.id=t.idtecnico LEFT JOIN soporte so ON so.id=t.idticket LEFT JOIN usuarios u ON u.id=so.idcliente "
                 "WHERE t.idticket=:i ORDER BY t.id DESC", i=tid)
    for m in msgs:
        m["contenido"] = _html.unescape(m["contenido"] or "")
    from .main import pagina
    return pagina(request, "ticket.html", s=s, msgs=msgs, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""),
                  otros=filas("SELECT so.id, so.asunto, COALESCE(NULLIF(lt.nombre,''), 'No asignado') tecnico, so.fecha_soporte, so.estado, "
                              "so.operador abierto, so.lastdate FROM soporte so LEFT JOIN login lt ON lt.id=so.idsoporte "
                              "WHERE so.idcliente=:c AND so.id<>:i ORDER BY so.id DESC", c=s["idcliente"], i=tid),
                  dps=filas("SELECT id, dp FROM departamentos ORDER BY id"),
                  tecnicos=_tecnicos_ticket(int(s.get("idsoporte") or 0)), tipos_trabajo=_tipos_trabajo(), orden=_orden_ticket(tid),
                  servicios=filas("SELECT p.plan, s.costo, s.ip, sv.nodo FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil "
                                  "LEFT JOIN server sv ON sv.id=s.nodo WHERE s.idcliente=:c", c=s["idcliente"]),
                  deuda=valor("SELECT COALESCE(SUM(total),0) FROM facturas WHERE idcliente=:c AND estado='No pagado'", c=s["idcliente"]))


@r.post("/tickets/{tid:int}/opciones")
async def ticket_opciones(request: Request, tid: int):
    f = await request.form()
    fc = (f.get("fecha_cerrado") or "").replace("T", " ")
    d = {"asunto": (f.get("asunto") or "")[:150], "dp": int(f.get("dp") or 0), "idsoporte": int(f.get("idsoporte") or 0),
         "estado": f.get("estado") or "abierto", "solicitante": f.get("solicitante") or "", "fechavisita": f.get("fechavisita") or "0000-00-00",
         "turno": f.get("turno") or "", "agendado": f.get("agendado") or "", "prioridad": int(f.get("prioridad") or 0),
         "motivo_cierre": f.get("motivo_cierre") or ""}
    if fc:
        d["fecha_cerrado"] = fc + (":00" if len(fc) == 16 else "")  # el navegador puede omitir los segundos
    elif d["estado"] == "cerrado":
        d["fecha_cerrado"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    crud.guardar("soporte", "id", tid, d)
    cid = valor("SELECT idcliente FROM soporte WHERE id=:i", i=tid)
    crud.log(int(cid or 0), _op(request), f"Ticket de soporte #{tid} actualizado")
    ord_txt = _a_orden(request, tid, str(f.get("tipo_trabajo") or "")) if d["idsoporte"] and d["estado"] != "cerrado" else ""
    return _ir(f"/tickets/{tid}", ok="Cambios guardados" + (f": {ord_txt}" if ord_txt else ""))


@r.post("/tickets/{tid:int}/mensaje/{mid:int}/eliminar")
def ticket_mensaje_eliminar(request: Request, tid: int, mid: int):
    with engine.begin() as c:
        c.execute(text("DELETE FROM ticket WHERE id=:m AND idticket=:t"), {"m": mid, "t": tid})
    return _ir(f"/tickets/{tid}", ok="Mensaje eliminado")


@r.get("/tickets/{tid:int}/adjunto/{mid:int}")
def ticket_adjunto(tid: int, mid: int):
    import os
    from fastapi.responses import FileResponse
    m = fila("SELECT adjunto FROM ticket WHERE id=:m AND idticket=:t", m=mid, t=tid)
    ruta = os.path.join("/archivos/tickets", str(tid), (m or {}).get("adjunto") or "")
    if not m or not m["adjunto"] or not os.path.isfile(ruta):
        return _ir(f"/tickets/{tid}", error="El adjunto no está en Inventa ISP (los de MikroWISP quedan en su servidor)")
    return FileResponse(ruta, filename=m["adjunto"])


@r.get("/tickets/{tid:int}/imprimir")
def ticket_imprimir(request: Request, tid: int):
    from fastapi.responses import HTMLResponse
    s = fila("SELECT s.*, u.nombre cliente, u.direccion_principal, u.movil, COALESCE(NULLIF(lt.nombre,''), 'No asignado') tecnico FROM soporte s "
             "LEFT JOIN usuarios u ON u.id=s.idcliente LEFT JOIN login lt ON lt.id=s.idsoporte WHERE s.id=:i", i=tid)
    if not s:
        from fastapi.responses import HTMLResponse as _H
        return _H("Ticket no encontrado", status_code=404)
    from .plantillas import formato
    p = formato("printsoporte") or {}
    if p.get("html"):
        from .plantillas import render
        cuerpo = render(p["html"], {"id_ticket": tid, "asunto_ticket": s["asunto"], "nombre_cliente": s["cliente"],
                                    "direccion_principal_cliente": s["direccion_principal"], "movil_cliente": s["movil"],
                                    "fecha_ticket": s["fecha_soporte"], "tecnico": s["tecnico"]})
    else:
        cuerpo = (f"<h2>Ticket #{tid:07d}</h2><p><b>{_html.escape(s['asunto'] or '')}</b></p><p>Cliente: {_html.escape(s['cliente'] or '')}<br>"
                  f"Dirección: {_html.escape(s['direccion_principal'] or '')}<br>Móvil: {_html.escape(s['movil'] or '')}<br>Técnico: {s['tecnico']}</p>")
    from .pdf import como_pdf
    return como_pdf(request, HTMLResponse(f"<html><head><meta charset='utf-8'><title>Ticket {tid}</title></head><body>{cuerpo}</body></html>"),
                    f"Ticket Nº {tid:07d}")


@r.post("/tickets/{tid:int}/responder")
async def ticket_responder(request: Request, tid: int):
    import os
    form = await request.form()
    nota = 1 if (form.get("nota") or request.query_params.get("nota") == "1") else 0
    contenido = (form.get("mensaje") or "").strip()
    if "<" not in contenido:
        contenido = _html.escape(contenido).replace("\n", "<br>")
    adj = ""
    up = form.get("adjunto")
    if up is not None and getattr(up, "filename", ""):
        carpeta = os.path.join("/archivos/tickets", str(tid))
        os.makedirs(carpeta, exist_ok=True)
        adj = "".join(ch for ch in os.path.basename(up.filename) if ch.isalnum() or ch in "._-")[:120] or "adjunto"
        with open(os.path.join(carpeta, adj), "wb") as fh:
            fh.write(await up.read())
    if not contenido and not adj:
        return _ir(f"/tickets/{tid}", error="Escribe una respuesta")
    with engine.begin() as c:
        c.execute(text("INSERT INTO ticket (idticket, contenido, adjunto, fecha_hora, idtecnico, state, nota) VALUES (:t, :c, :a, NOW(), :o, 1, :n)"),
                  {"t": tid, "c": contenido, "a": adj, "o": _op(request), "n": nota})
        if not nota:
            if form.get("cerrar"):  # «Responder y Cerrar Ticket»
                c.execute(text("UPDATE soporte SET estado='cerrado', fecha_cerrado=NOW(), lastdate=NOW() WHERE id=:i"), {"i": tid})
            else:
                c.execute(text("UPDATE soporte SET estado='respondido', lastdate=NOW() WHERE id=:i"), {"i": tid})
    cid = valor("SELECT idcliente FROM soporte WHERE id=:i", i=tid)
    crud.log(int(cid or 0), _op(request), f"Nueva respuesta de ticket soporte #{tid}")
    return _ir(f"/tickets/{tid}", ok="Respuesta registrada y ticket cerrado" if form.get("cerrar") and not nota else "Respuesta registrada")


def _volver_tickets(request) -> str:
    """Vuelve a la misma pestaña de tickets (Esperando / Contestados / Cerrados) desde donde se hizo la acción."""
    ref = request.headers.get("referer", "")
    if "/clientes/" in ref:
        return crud.volver_ficha(request, "/tickets")
    for a in ("answered", "close", "open"):
        if f"action={a}" in ref:
            return f"/tickets?action={a}"
    return "/tickets"


@r.post("/tickets/{tid:int}/cerrar")
def ticket_cerrar(request: Request, tid: int):
    with engine.begin() as c:
        c.execute(text("UPDATE soporte SET estado='cerrado', fecha_cerrado=NOW() WHERE id=:i"), {"i": tid})
    cid = valor("SELECT idcliente FROM soporte WHERE id=:i", i=tid)
    crud.log(int(cid or 0), _op(request), f"Ticket de soporte cerrado #{tid}")
    return _ir(_volver_tickets(request), ok=f"Ticket #{tid} cerrado")


@r.post("/tickets/{tid:int}/eliminar")
def ticket_eliminar(request: Request, tid: int):
    cid = valor("SELECT idcliente FROM soporte WHERE id=:i", i=tid)
    with engine.begin() as c:
        c.execute(text("DELETE FROM ticket WHERE idticket=:i"), {"i": tid})
        c.execute(text("DELETE FROM soporte WHERE id=:i"), {"i": tid})
    crud.log(int(cid or 0), _op(request), f"Ticket de soporte eliminado #{tid}")
    return _ir(_volver_tickets(request), ok=f"Ticket #{tid} eliminado")


def _tecnicos_ticket(actual: int = 0) -> list[dict]:
    """Técnicos del ERP con usuario (Julio 07/12: el ticket con técnico le llega a su agenda); se conserva el ya asignado."""
    from . import ventas_campo as vc
    con, _sin = vc.tecnicos_erp()
    lst = [{"id": x["id"], "nombre": x["nombre"], "username": x["username"]} for x in con]
    if actual and actual not in {x["id"] for x in lst}:
        x = fila("SELECT id, username, nombre FROM login WHERE id=:i", i=actual)
        if x:
            lst.append({"id": int(x["id"]), "nombre": f'{x["nombre"] or x["username"]} (no es técnico ERP)', "username": x["username"]})
    return lst


def _tipos_trabajo():
    from . import ordenes
    return [(k, ordenes.TIPOS[k]) for k in ordenes.TIPOS_TICKET]


def _orden_ticket(tid: int):
    from . import ordenes
    ordenes.tablas()
    o = fila("SELECT * FROM iw_erp_ordenes WHERE ticket_id=:t ORDER BY id DESC LIMIT 1", t=int(tid))
    return ordenes._decorar(o) if o else None


def _a_orden(request, tid: int, tipo: str) -> str:
    from . import ordenes
    try:
        return ordenes.desde_ticket(tid, tipo, _op(request))
    except Exception as e:  # noqa: BLE001
        return f"no se pudo crear la orden de trabajo ({e})"


def _campos_ticket():
    dps = [(str(x["id"]), x["dp"]) for x in filas("SELECT id, dp FROM departamentos ORDER BY id")]
    tecs = [("0", "Sin asignar")] + [(str(x["id"]), x["nombre"] or x["username"]) for x in _tecnicos_ticket()]
    clis = [("", "seleccionar cliente")] + [(str(x["id"]), f'{x["nombre"]} ({x["id"]})')
                                             for x in filas("SELECT id, nombre FROM usuarios WHERE estado<>'RETIRADO' ORDER BY nombre")]
    return [("", [Campo("idcliente", "Cliente", "select", clis, requerido=True),
                  Campo("dp", "Departamento", "select", dps), Campo("idsoporte", "Técnico", "select", tecs),
                  Campo("tipo_trabajo", "Tipo de trabajo (si hay técnico)", "select", _tipos_trabajo()),
                  Campo("asunto", "Asunto del ticket", requerido=True), Campo("solicitante", "Nombre solicitante"),
                  Campo("fechavisita", "Fecha visita", "fechaturno", [(" (MAÑANA)", "Turno mañana"), (" (TARDE)", "Turno tarde")]),
                  Campo("agendado", "Agendado desde", "select", [("oficina", "Oficina"), ("cliente", "Cliente"), ("VIA TELEFONICA", "Vía telefónica"),
                                                                 ("PRESENCIAL", "Presencial"), ("PAGINA WEB", "Página Web"), ("RED SOCIAL", "Redes sociales")]),
                  Campo("prioridad", "Prioridad", "select", [("0", "Seleccionar prioridad..."), ("1", "Baja"), ("2", "Media"), ("3", "Alta")]),
                  Campo("email", "Enviar email al cliente", "switch"),
                  Campo("adjunto", "Archivo Ajdunto", "archivo"),
                  Campo("mensaje", "", "editor", requerido=True, placeholder="Ingrese detalles del ticket")])]


@r.get("/tickets/nuevo")
def ticket_nuevo(request: Request, cliente: int = 0):
    from datetime import date as _d
    return _pagina(request, "form.html", titulo="Nuevo Ticket", grupos=_campos_ticket(), boton="Abrir ticket", dos_col=True,
                   ancho=["email", "mensaje"], valores={"idcliente": cliente or "", "turno": " (TARDE)" if datetime.now().hour >= 12 else " (MAÑANA)",
                                                        "agendado": "oficina", "fechavisita": _d.today().isoformat(), "email": "on"}, volver="/tickets")


@r.post("/tickets/nuevo")
async def ticket_crear(request: Request):
    import os
    form = await request.form()
    try:
        cid = int(form.get("idcliente") or 0)
        if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
            raise ValueError("Cliente no encontrado")
        d = crud.completar("soporte", {"idcliente": cid, "idsoporte": int(form.get("idsoporte") or 0), "asunto": (form.get("asunto") or "")[:150],
                                       "fecha_soporte": datetime.now(), "estado": "abierto", "operador": request.state.op["usuario"],
                                       "solicitante": (form.get("solicitante") or "")[:100], "fechavisita": form.get("fechavisita") or "0000-00-00",
                                       "turno": form.get("turno") or "", "agendado": form.get("agendado") or "oficina",
                                       "lastdate": datetime.now(), "dp": int(form.get("dp") or 0), "prioridad": int(form.get("prioridad") or 0)})
        tid = crud.guardar("soporte", "id", 0, d)
        adj = ""
        up = form.get("adjunto")
        if up is not None and getattr(up, "filename", ""):
            carpeta = os.path.join("/archivos/tickets", str(tid))
            os.makedirs(carpeta, exist_ok=True)
            adj = "".join(ch for ch in os.path.basename(up.filename) if ch.isalnum() or ch in "._-")[:120] or "adjunto"
            with open(os.path.join(carpeta, adj), "wb") as fh:
                fh.write(await up.read())
        with engine.begin() as c:
            c.execute(text("INSERT INTO ticket (idticket, contenido, adjunto, fecha_hora, idtecnico, state, nota) VALUES (:t, :c, :a, NOW(), :o, 1, 0)"),
                      {"t": tid, "c": (form.get("mensaje") or "") if "<" in (form.get("mensaje") or "") else _html.escape(form.get("mensaje") or "").replace("\n", "<br>"),
                       "a": adj, "o": _op(request)})
        crud.log(cid, _op(request), f"Nuevo Ticket de soporte Agregado #{tid}")
        ord_txt = _a_orden(request, tid, str(form.get("tipo_trabajo") or "")) if int(form.get("idsoporte") or 0) else ""
        correo = (valor("SELECT correo FROM usuarios WHERE id=:i", i=cid) or "").split(",")[0].strip()
        if form.get("email") and "@" in correo:  # «Enviar email al cliente»: queda en cola (envío real desactivado)
            with engine.begin() as c:
                c.execute(text("INSERT INTO mail (userid, asunto, cuerpo, adjunto, enviado, estado, mailremitente, maildestino, log, pdfpayu, facturaid) "
                               "VALUES (:u, :a, :b, '', NOW(), 'pendiente', :r, :d, 'En cola', '', 0)"),
                          {"u": cid, "a": f"Ticket de soporte #{tid:07d} - {(form.get('asunto') or '')[:150]}",
                           "b": form.get("mensaje") or "", "r": valor("SELECT value FROM tblconfiguration WHERE setting='correo_soporte'") or "", "d": correo})
    except Exception as e:  # noqa: BLE001
        return _ir("/tickets/nuevo", error=str(e))
    return _ir(f"/tickets/{tid}", ok="Ticket creado" + (f": {ord_txt}" if ord_txt else ""))


# ================================================================ MENSAJERÍA
@r.get("/mensajeria/enviados")
def sms_enviados(request: Request, ver: str = ""):
    from . import notificar
    notificar.tablas()
    cond = "WHERE m.proveedor=12 AND e.estado='failed'" if ver == "fallidos" else ""
    lista = filas("SELECT m.id, u.nombre cliente, m.enviado fecha, m.ndestino, m.stado, m.proveedor gateway, m.mensaje, m.error log, "
                  "m.adjunto, e.estado wa FROM smsmensajes m LEFT JOIN usuarios u ON u.id=m.user LEFT JOIN iw_msg_wa_estado e ON e.cola_id=m.id "
                  f"{cond} ORDER BY m.id DESC LIMIT 300")
    nombres = {t[0]: t[1] for t in notificar.TIPOS} | {t[0]: t[1] for t in getattr(notificar, "ALERTAS", [])}
    for x in lista:
        st = (x["stado"] or "").lower()
        if int(x["gateway"] or 0) == 12 and st == "enviado" and x["wa"]:
            st = {"sent": "enviado", "delivered": "entregado", "read": "leído", "failed": "falló"}.get(x["wa"], st)
        x["stado_color"] = ("#1e88e5" if st == "leído" else "#43a047" if st in ("enviado", "entregado", "ok", "success", "sent")
                            else "#e69a28" if st == "pendiente" else "#e05545")
        x["stado"] = st.upper()
        x["gateway"] = {12: "WhatsApp", 20: "Telegram"}.get(int(x["gateway"] or 0), "SMS")
        a = x.pop("adjunto", None) or ""
        x["tipo"] = (nombres.get(a[5:], a[5:]) if a.startswith("auto:") else
                     "Alerta: " + nombres.get(a[7:], a[7:]) if a.startswith("alerta:") else "Envío masivo" if a.startswith("masivo:")
                     else "Prueba" if a == "prueba" else "Manual / sistema")
    r30 = fila("SELECT COUNT(*) n, SUM(estado IN ('delivered','read')) ent, SUM(estado='read') leidos, SUM(estado='failed') fallos "
               "FROM iw_msg_wa_estado WHERE enviado >= NOW() - INTERVAL 30 DAY") or {}
    nota = "«Volver enviar» manda el mensaje en el momento por el mismo canal."
    if int(r30.get("n") or 0):
        nota += (f"<br>WhatsApp últimos 30 días: {int(r30['n'])} enviados · <b style='color:#43a047'>{int(r30['ent'] or 0)} entregados</b> "
                 f"(Meta cobra solo estos) · {int(r30['leidos'] or 0)} leídos · <b style='color:#e05545'>{int(r30['fallos'] or 0)} fallaron</b> "
                 + ("— <a href='/mensajeria/enviados'>ver todos</a>" if ver == "fallidos" else "— <a href='/mensajeria/enviados?ver=fallidos'>ver los que fallaron</a> para revisar esos números"))
    return _pagina(request, "lista.html", titulo="WHATSAPP QUE FALLARON" if ver == "fallidos" else "SMS ENVIADOS", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("cliente", "Cliente", ""), ("fecha", "Fecha", ""), ("ndestino", "Nº Destino", ""),
                             ("stado", "Estado", "lbl"), ("gateway", "Gateway", ""), ("tipo", "Tipo de mensaje", ""), ("mensaje", "Mensaje", ""), ("log", "Log", "")],
                   acciones=[{"post": "/mensajeria/enviados/{id}/reenviar", "titulo": "Volver enviar", "icono": "fa-solid fa-rotate-right",
                              "confirma": "¿Volver a enviar este mensaje? Sale en el momento."}],
                   nota=nota)


@r.post("/mensajeria/enviados/{mid:int}/reenviar")
def sms_reenviar(request: Request, mid: int):
    m = fila("SELECT * FROM smsmensajes WHERE id=:i", i=mid)
    if not m:
        return _ir("/mensajeria/enviados", error="SMS no encontrado")
    from . import sms
    canal = {12: "wa", 20: "telegram"}.get(int(m["proveedor"] or 0), "sms")
    nom = sms.CANALES[canal][0]
    cli = int(m["user"] or 0)
    ok, det = sms.enviar_uno(cli, m["ndestino"], m["mensaje"], canal, valor("SELECT nombre FROM usuarios WHERE id=:i", i=cli) or "",
                             m["archivo"] if canal == "wa" else "")
    crud.log(cli, _op(request), f"{nom} reenviado a {m['ndestino']}: {'enviado' if ok else 'error'}")
    return _ir(crud.volver_ficha(request, "/mensajeria/enviados"), **({"ok": f"{nom} enviado a {m['ndestino']}"} if ok else {"error": f"El {nom} no salió: {det[:200]}"}))


@r.get("/mensajeria/recibidos")
def sms_recibidos(request: Request):
    lista = filas("SELECT s.id, u.nombre cliente, s.fecha, s.numero, IF(s.view=1,'LEÍDO','NUEVO') estado, s.mensaje FROM smsinbox s "
                  "LEFT JOIN usuarios u ON u.id=s.cliente ORDER BY s.id DESC LIMIT 300")
    return _pagina(request, "lista.html", titulo="SMS RECIBIDOS", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("cliente", "Cliente", ""), ("fecha", "Fecha", ""), ("numero", "Nº Móvil", ""),
                             ("estado", "Estado", "lbl"), ("mensaje", "Mensaje", "")])
