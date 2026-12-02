"""Servicios: planes de Internet, Voz y Personalizados (mismos campos que MikroWISP).

Internet: `perfiles`. La velocidad se guarda como MikroWISP: "subidaK/descargaK" en `velocidad`.
Voz: `perfilesvoip`. Personalizados: `productos` con tipo='otro'.
Por ahora solo se guarda en la base: la creación de colas/perfiles en los MikroTik ("No crear
reglas" desmarcado) se hará con la conexión a la red.
"""
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from . import crud
from .crud import Campo
from .db import fila, filas, valor

r = APIRouter()
PRIORIDAD = [(str(i), f"{'Baja' if i >= 7 else ('Normal' if i >= 4 else 'Alto')} ({i})") for i in range(8, 0, -1)]


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    q = (sep + "ok=" + quote(ok)) if ok else ((sep + "error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


def _todos(g):
    return [c for _, cs in g for c in cs]


PESTANAS = [("internet", "/planes", "Internet"), ("voz", "/planes/voz", "Voz"), ("otros", "/planes/otros", "Personalizado")]


# ---------------------------------------------------------------- Internet
def _kbps(v):
    v = (v or "").strip().upper().replace("K", "")
    return v


def _grupos_internet():
    routers = [("0", "Todos los Routers")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    return [
        ("Configuración General", [
            Campo("plan", "Nombre Plan", requerido=True), Campo("descripcion", "Descripción", "area",
                                                                 ayuda="Texto que va en la factura"),
            Campo("new_dsc", "Nueva descripción", "check", ayuda="Aplicar la descripción a todos los servicios con este plan"),
            Campo("costo", "Precio Plan", "numero", requerido=True),
            Campo("new_price", "Nuevo precio", "check", ayuda="Aplicar el precio a todos los servicios con este plan"),
            Campo("impuesto", "Impuesto (%)", "numero"),
            Campo("id_mikrotik", "Routers", "select", routers),
            Campo("api", "No crear reglas", "select", [("1", "Sí (no crear reglas en el MikroTik)"), ("0", "No (crear reglas)")]),
            Campo("is_disabled", "Desactivar", "select", [("0", "No"), ("1", "Sí")]),
            Campo("reuso", "Reuso", "numero")]),
        ("Velocidad", [
            Campo("descarga", "Descarga Kbps", requerido=True), Campo("subida", "Subida Kbps", requerido=True),
            Campo("limitat", "Limit AT", "numero", ayuda="% garantizado"), Campo("burst_limit", "Burst Limit", "numero"),
            Campo("burst_threshold", "Burst threshold", "numero"), Campo("burst_time", "Burst Time", "numero"),
            Campo("prioridad", "Prioridad", "select", PRIORIDAD), Campo("lista", "Addresslist"),
            Campo("profile", "Profile (PPPoE)"), Campo("pcq", "Addresslist Mikrotik (PCQ)"), Campo("parent", "Parent")]),
        ("Reducir Velocidad", [Campo("limit_down", "Descarga", ayuda="Velocidad al aplicar 'Bajar velocidad' por deuda"),
                               Campo("limit_up", "Subida")]),
    ]


@r.get("/planes")
def internet(request: Request):
    lista = filas(
        "SELECT p.id, p.plan, p.velocidad, p.costo, p.is_disabled, SUM(u.estado='ACTIVO') activos, "
        "SUM(u.estado='SUSPENDIDO') suspendidos FROM perfiles p LEFT JOIN tblservicios s ON s.idperfil=p.id "
        "LEFT JOIN usuarios u ON u.id=s.idcliente GROUP BY p.id ORDER BY p.id")
    for x in lista:
        sub, _, baj = (x["velocidad"] or "/").partition("/")
        x["descarga"], x["subida"] = baj.replace("K", ""), sub.replace("K", "")
        x["activos"], x["suspendidos"] = int(x["activos"] or 0), int(x["suspendidos"] or 0)
        if int(x["is_disabled"] or 0):  # como MikroWISP: etiqueta naranja junto al nombre
            x["plan_extra"] = ' <span class="lbl" style="background:#f59c1a;font-size:9px">DESACTIVADO</span>'
    return _pagina(request, "lista.html", titulo="Servicios de internet", pk="id", filas=lista, pestanas=PESTANAS,
                   pestana="internet",
                   columnas=[("id", "ID", ""), ("plan", "Nombre", "link"), ("descarga", "Descarga Kbps", "num"),
                             ("subida", "Subida Kbps", "num"), ("costo", "Precio", "soles"), ("activos", "Activos", "badge"),
                             ("suspendidos", "Suspendidos", "badge2")],
                   url_nuevo="/planes/nuevo", url_editar="/planes/{id}", modal_tam="lg", sin_modal_editar=True,
                   url_eliminar="/planes/{id}/eliminar")


@r.get("/planes/nuevo")
@r.get("/planes/{pid:int}")
def internet_form(request: Request, pid: int = 0):
    v = dict(fila("SELECT * FROM perfiles WHERE id=:i", i=pid) or {}) if pid else {
        "impuesto": "18", "prioridad": "8", "limitat": "10", "reuso": "1", "api": "1", "is_disabled": "0", "id_mikrotik": "0"}
    if pid and v:
        sub, _, baj = (v.get("velocidad") or "/").partition("/")
        v["descarga"], v["subida"] = baj.replace("K", ""), sub.replace("K", "")
    if not pid:  # «Nuevo Perfil» de MikroWISP: una sola ventana (las pestañas son para Editar)
        return _pagina(request, "plan_nuevo.html", v=v, prioridad=PRIORIDAD)
    usos = valor("SELECT COUNT(*) FROM tblservicios WHERE idperfil=:i", i=pid) if pid else 0
    nota = f"Este plan lo usan {usos} servicios. Cambiar el precio aquí no cambia el costo ya asignado a cada servicio." if usos else ""
    routers = [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    sel = [x for x in str(v.get("id_mikrotik") or "0").split(",") if x and x != "0"]
    return _pagina(request, "plan_internet.html", v=v, routers=routers, sel_routers=sel, prioridad=PRIORIDAD, nota=nota)


@r.post("/planes/nuevo")
@r.post("/planes/{pid:int}")
async def internet_guardar(request: Request, pid: int = 0):
    try:
        form = await request.form()
        d = crud.valores_form(_todos(_grupos_internet()), form)
        d["id_mikrotik"] = ",".join(x for x in form.getlist("id_mikrotik") if x and x != "0") or "0"
        d["api"] = "1" if form.get("api") else "0"
        d["is_disabled"] = "1" if form.get("is_disabled") else "0"
        baj, sub = _kbps(d.pop("descarga")), _kbps(d.pop("subida"))
        if not (baj.isdigit() and sub.isdigit()):
            raise ValueError("Descarga y Subida deben ser números en Kbps (ej. 100000)")
        d["velocidad"] = f"{sub}K/{baj}K"
        nuevo_precio, nueva_desc = d.pop("new_price", "") == "on", d.pop("new_dsc", "") == "on"
        if not pid:
            d = crud.completar("perfiles", d)
        pid = crud.guardar("perfiles", "id", pid, d)
        from sqlalchemy import text as _t
        from .db import engine as _e
        with _e.begin() as c:
            if nuevo_precio:
                c.execute(_t("UPDATE tblservicios SET costo=:c WHERE idperfil=:i"), {"c": d["costo"], "i": pid})
            if nueva_desc:
                c.execute(_t("UPDATE tblservicios SET descripcion=:d WHERE idperfil=:i"), {"d": d.get("descripcion", ""), "i": pid})
    except Exception as e:  # noqa: BLE001
        return _ir(f"/planes/{pid or 'nuevo'}", error=str(e))
    return _ir("/planes", ok="Plan guardado")


@r.post("/planes/{pid:int}/eliminar")
def internet_eliminar(pid: int):
    n = valor("SELECT COUNT(*) FROM tblservicios WHERE idperfil=:i", i=pid)
    if n:
        return _ir("/planes", error=f"No se puede eliminar: {n} servicios usan este plan")
    crud.eliminar("perfiles", "id", pid)
    return _ir("/planes", ok="Plan eliminado")


# ---------------------------------------------------------------- Voz y Personalizado
GRUPOS_VOZ = [("", [
    Campo("plan", "Nombre", requerido=True, placeholder="Plan minutos Libre"),
    Campo("costo", "Precio", "numero", requerido=True, placeholder="100"),
    Campo("impuesto", "Impuesto (%)", "numero", placeholder="18", sufijo="%"),
    Campo("minutos", "Minutos", placeholder="100"),
    Campo("valorfijo", "Costo tel. Fijo", "numero", placeholder="100"),
    Campo("valormovil", "Costo tel. Móvil", "numero", placeholder="100"),
    Campo("descripcion", "Descripción", "area", nota="* Texto para facturación"),
    Campo("notas", "Notas", "area", placeholder="Nota")])]
GRUPOS_OTRO = [("", [
    Campo("producto", "Nombre", requerido=True, placeholder="Servicio TV Básico"),
    Campo("costo", "Precio", "numero", requerido=True, placeholder="100"),
    Campo("new_price", "Nuevo precio", "switch", tip="Al guardar, el precio se aplica a todos los clientes que tienen este servicio"),
    Campo("impuesto", "Impuesto (%)", "numero", sufijo="%"),
    Campo("clave_invoice", "Clave/Código SAT,SUNAT,etc.", placeholder="100", nota="*Esto código es utilizado para Facturación Electrónica"),
    Campo("descripcion", "Descripción", "area", nota="* Texto para facturación")])]


@r.get("/planes/voz")
def voz(request: Request):
    lista = filas("SELECT p.id, p.plan, p.costo, SUM(u.estado='ACTIVO') activos, SUM(u.estado='SUSPENDIDO') suspendidos, "
                  "SUM(u.estado='RETIRADO') retirados FROM perfilesvoip p LEFT JOIN tblserviciosvoip s ON s.idperfil=p.id "
                  "LEFT JOIN usuarios u ON u.id=s.cliente GROUP BY p.id ORDER BY p.id")
    return _pagina(request, "lista.html", titulo="Servicios voz", pk="id", filas=lista, pestanas=PESTANAS, pestana="voz",
                   columnas=[("id", "ID", ""), ("plan", "Nombre", "link"), ("costo", "Precio", "soles"),
                             ("activos", "Activos", "badge"), ("suspendidos", "Suspendidos", "badge2")],
                   url_nuevo="/planes/voz/nuevo", url_editar="/planes/voz/{id}", url_eliminar="/planes/voz/{id}/eliminar")


@r.get("/planes/otros")
def otros(request: Request):
    lista = filas("SELECT p.id, p.producto, p.costo, p.impuesto, "
                  " (SELECT COUNT(*) FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.tiposervicio='otro' AND s.idperfil=p.id AND u.estado='ACTIVO') activos, "
                  " (SELECT COUNT(*) FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.tiposervicio='otro' AND s.idperfil=p.id AND u.estado='SUSPENDIDO') suspendidos, "
                  " 0 retirados FROM productos p WHERE p.tipo='otro' ORDER BY p.id")
    return _pagina(request, "lista.html", titulo="Servicios Personalizados", pk="id", filas=lista, pestanas=PESTANAS,
                   pestana="otros",
                   columnas=[("producto", "Nombre", "link"), ("costo", "Precio", "soles"), ("impuesto", "Impuesto %", "num"),
                             ("activos", "Activos", "badge"), ("suspendidos", "Suspendidos", "badge2")],
                   url_nuevo="/planes/otros/nuevo", url_editar="/planes/otros/{id}", url_eliminar="/planes/otros/{id}/eliminar",
                   acciones=[{"url": "/planes/otros/{id}/masivo", "titulo": "Agregar servicio de forma masiva", "icono": "fa-solid fa-users", "modal": "md"}],
                   nota="Son cargos que se agregan a una factura (instalación, mora, penalidad…).")


@r.get("/planes/otros/{pid:int}/masivo")
def otros_masivo(request: Request, pid: int):
    pr = fila("SELECT id, producto, costo FROM productos WHERE id=:i", i=pid)
    pops = [("0", "Todos")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    zonas = [("0", "Todas")] + [(str(x["id"]), x["zona"]) for x in filas("SELECT id, zona FROM zonas ORDER BY zona")]
    g = [(f"Agregar '{pr['producto'] if pr else ''}' de forma masiva", [
        Campo("nodo", "Router", "select", pops), Campo("zona", "Ubicación", "select", zonas),
        Campo("estado", "Clientes", "select", [("ACTIVO", "Activos"), ("SUSPENDIDO", "Suspendidos"), ("", "Activos y suspendidos")]),
        Campo("costo", "Costo", "numero")])]
    return _pagina(request, "form.html", titulo="Agregar servicio de forma masiva", grupos=g,
                   valores={"costo": pr["costo"] if pr else "", "estado": "ACTIVO"}, volver="/planes/otros", boton="Agregar",
                   nota="Se agregará este servicio personalizado a cada cliente que cumpla el filtro (solo en la copia de la base).")


@r.post("/planes/otros/{pid:int}/masivo")
async def otros_masivo_guardar(request: Request, pid: int):
    from sqlalchemy import text as _t
    from .db import engine
    f = await request.form()
    pr = fila("SELECT id, producto, costo FROM productos WHERE id=:i", i=pid)
    if not pr:
        return _ir("/planes/otros", error="Servicio no encontrado")
    cond, p = ["u.estado<>'RETIRADO'"], {}
    if f.get("estado"):
        cond.append("u.estado=:e"); p["e"] = f.get("estado")
    if int(f.get("nodo") or 0):
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.nodo=:n)"); p["n"] = int(f.get("nodo"))
    if int(f.get("zona") or 0):
        cond.append("a.zona=:z"); p["z"] = int(f.get("zona"))
    ids = [x["id"] for x in filas(f"SELECT u.id FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE {' AND '.join(cond)}", **p)]
    costo = f.get("costo") or pr["costo"]
    with engine.begin() as c:
        for cid in ids:
            c.execute(_t("INSERT INTO tblservicios (idcliente, idperfil, nodo, descripcion, costo, tiposervicio, status_user, instalado, ip, pppuser, "
                         "ppppass, mac, ipap, antena, emisor, user_ubnt, pass_ubnt, redipv4, coordenadas, direccion, snmp_comunidad, firewall_state, "
                         "smartolt, limitado, ppp_routes, ppp_localaddress, idnap, portnap, onu_sn, onu_ssid_wifi, onu_password_wifi, personalizados, "
                         "smartolt_catv, ipv6, ipv6_duid, trapemn_id, trapemn_data, tipoipv4) VALUES (:c, :p, 0, :d, :co, 'otro', 'OFFLINE', CURDATE(), '', '', "
                         "'', '', '', 0, 0, '', '', 0, '', '', '', '', '', 0, '', '', 0, 0, '', '', '', '', 0, '', '', 0, '', 0)"),
                      {"c": cid, "p": pid, "d": pr["producto"], "co": costo})
    return _ir("/planes/otros", ok=f"Servicio '{pr['producto']}' agregado a {len(ids)} clientes")


def _crud_simple(slug, tabla, grupos, titulo, extra=None, titulo_edit=None, al_guardar=None):
    @r.get(f"/planes/{slug}/nuevo")
    @r.get(f"/planes/{slug}/{{iid:int}}")
    def _form(request: Request, iid: int = 0):
        v = fila(f"SELECT * FROM {tabla} WHERE id=:i", i=iid) if iid else {"impuesto": "18"}
        return _pagina(request, "form.html", titulo=(titulo_edit or "Editar " + titulo) if iid else "Nuevo " + titulo, grupos=grupos,
                       valores=v or {}, volver=f"/planes/{slug}")

    @r.post(f"/planes/{slug}/nuevo")
    @r.post(f"/planes/{slug}/{{iid:int}}")
    async def _guardar(request: Request, iid: int = 0):
        try:
            d = crud.valores_form(_todos(grupos), await request.form())
            nuevo_precio = d.pop("new_price", "") == "on"
            if not iid:
                d = crud.completar(tabla, {**d, **(extra or {})})
            iid2 = crud.guardar(tabla, "id", iid, d)
            if al_guardar and nuevo_precio:
                al_guardar(iid or iid2, d)
        except Exception as e:  # noqa: BLE001
            return _ir(f"/planes/{slug}/{iid or 'nuevo'}", error=str(e))
        return _ir(f"/planes/{slug}", ok="Guardado")

    @r.post(f"/planes/{slug}/{{iid:int}}/eliminar")
    def _eliminar(iid: int):
        crud.eliminar(tabla, "id", iid)
        return _ir(f"/planes/{slug}", ok="Eliminado")


def _precio_otro(pid, d):
    from sqlalchemy import text as _t
    from .db import engine as _e
    with _e.begin() as c:
        c.execute(_t("UPDATE tblservicios SET costo=:c WHERE tiposervicio='otro' AND idperfil=:i"), {"c": d["costo"], "i": pid})


_crud_simple("voz", "perfilesvoip", GRUPOS_VOZ, "servicio voz")
_crud_simple("otros", "productos", GRUPOS_OTRO, "Perfil", {"tipo": "otro", "medida": ""}, al_guardar=_precio_otro)
