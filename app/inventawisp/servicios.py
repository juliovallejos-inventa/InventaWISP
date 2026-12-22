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


def _subtabs(act: str, est: str = "") -> str:
    """Pestañas dentro de Internet: planes importados (de MikroWISP y los de siempre) y planes promocionales (nuevos).
    Julio 19/12: además filtro Activos / Desactivados / Todos."""
    from . import promociones
    promociones.tablas()
    n = valor("SELECT COUNT(*) FROM iw_promociones WHERE es_plan=1") or 0
    vq = {"todos": "", "imp": "vista=importados", "promo": "vista=promo"}
    u = lambda v, e: "/planes" + ("?" + "&".join(x for x in (vq[v], f"estado={e}" if e else "") if x) if (vq[v] or e) else "")  # noqa: E731
    b = lambda k, url, t, on: (f'<a href="{url}" class="btn{" prim" if on else ""}" style="border-radius:16px">{t}</a>')  # noqa: E731
    return ('<div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap;align-items:center">'
            + b("todos", u("todos", est), '<i class="fa-solid fa-layer-group"></i> Todos', act == "todos")
            + b("imp", u("imp", est), '<i class="fa-solid fa-box-archive"></i> Planes importados', act == "imp")
            + b("promo", u("promo", est), f'<i class="fa-solid fa-tags"></i> Con promoción ({n})', act == "promo")
            + '<span style="width:1px;height:22px;background:#ccd0d4;margin:0 4px"></span>'
            + b("", u(act, "activos"), '<i class="fa-solid fa-circle-check"></i> Activos', est == "activos")
            + b("", u(act, "desactivados"), '<i class="fa-solid fa-ban"></i> Desactivados', est == "desactivados")
            + b("", u(act, "todos"), 'Todos los estados', est == "todos") + '</div>')


@r.get("/planes")
def internet(request: Request, vista: str = "", estado: str = "activos"):
    from . import promociones
    promociones.tablas()
    estado = estado if estado in ("activos", "desactivados", "todos") else "activos"  # Julio 19/12: Activos por defecto
    w_est = {"activos": " AND COALESCE(p.is_disabled,0)=0", "desactivados": " AND COALESCE(p.is_disabled,0)=1"}.get(estado, "")
    from . import provision
    from .contrato_inventa import plan_partes
    provision.tabla_plan()
    tvs = {int(x["perfil_id"]): int(x["con_tv"]) for x in filas("SELECT perfil_id, con_tv FROM iw_plan_extra WHERE con_tv IS NOT NULL")}

    def tv(x):  # columna TV: el interruptor «Incluye TV» del plan
        return ("Sí", "#2d7ff9") if tvs.get(int(x["id"]), plan_partes(x["plan"])["tv"]) else ("No", "#7b8794")
    if vista == "promo":
        lst = filas("SELECT p.id, p.plan, p.velocidad, p.costo, p.is_disabled, pr.id promo_id, pr.tipo, pr.valor, pr.meses, pr.permanencia, "
                    "pr.vigente_hasta, (SELECT COUNT(*) FROM tblservicios s WHERE s.idperfil=p.id) servicios FROM iw_promociones pr "
                    "JOIN perfiles p ON p.id=pr.idperfil WHERE pr.es_plan=1" + w_est + " ORDER BY p.plan")
        for x in lst:
            sub, _, baj = (x["velocidad"] or "/").partition("/")
            x["descarga"] = baj.replace("K", "")
            x["tv"], x["tv_color"] = tv(x)
            x["cond"] = promociones.texto_condicion(x)
            x["perm"] = f"{x['permanencia']} meses" if int(x["permanencia"] or 0) else "Sin permanencia"
            x["terminos"] = f'<a href="/planes/promociones/{x["promo_id"]}" data-modal="md" title="Editar condiciones de la promoción"><i class="fa-solid fa-tags"></i></a>'
        return _pagina(request, "lista.html", titulo="Planes promocionales", pk="id", filas=lst, pestanas=PESTANAS, pestana="internet",
                       arriba=_subtabs("promo", estado),
                       columnas=[("id", "ID", ""), ("plan", "Nombre", "link"), ("tv", "TV", "lbl"), ("descarga", "Descarga Kbps", "num"), ("costo", "Precio normal", "soles"),
                                 ("cond", "Promoción", ""), ("perm", "Contrato", ""), ("vigente_hasta", "Se vende hasta", "fecha"),
                                 ("servicios", "Servicios", "badge"), ("terminos", "", "html")],
                       url_nuevo="/planes/nuevo?promo=1", url_editar="/planes/{id}", modal_tam="lg", sin_modal_editar=True,
                       url_eliminar="/planes/{id}/eliminar",
                       nota="Planes nuevos con precio especial los primeros meses y contrato mínimo. Al asignar el plan a un servicio, la "
                            "promoción se aplica sola; al terminar, se cobra el precio normal. Los planes importados no cambian.")
    lista = filas(
        "SELECT p.id, p.plan, p.velocidad, p.costo, p.is_disabled, SUM(u.estado='ACTIVO') activos, "
        "SUM(u.estado='SUSPENDIDO') suspendidos FROM perfiles p LEFT JOIN tblservicios s ON s.idperfil=p.id "
        "LEFT JOIN usuarios u ON u.id=s.idcliente WHERE 1=1" + w_est
        + (" AND p.id NOT IN (SELECT idperfil FROM iw_promociones WHERE es_plan=1)" if vista == "importados" else "")
        + " GROUP BY p.id ORDER BY p.plan")
    promo_ids = {int(x["idperfil"]) for x in filas("SELECT idperfil FROM iw_promociones WHERE es_plan=1")}
    for x in lista:
        sub, _, baj = (x["velocidad"] or "/").partition("/")
        x["descarga"], x["subida"] = baj.replace("K", ""), sub.replace("K", "")
        x["activos"], x["suspendidos"] = int(x["activos"] or 0), int(x["suspendidos"] or 0)
        x["plan_extra"] = (' <span class="lbl" style="background:#8753de;font-size:9px"><i class="fa-solid fa-tags"></i> PROMOCIÓN</span>'
                           if int(x["id"]) in promo_ids else "")
        x["tv"], x["tv_color"] = tv(x)
        if int(x["is_disabled"] or 0):  # como MikroWISP: etiqueta naranja junto al nombre
            x["plan_extra"] += ' <span class="lbl" style="background:#f59c1a;font-size:9px">DESACTIVADO</span>'
    return _pagina(request, "lista.html", titulo="Servicios de internet", pk="id", filas=lista, pestanas=PESTANAS,
                   pestana="internet", arriba=_subtabs("imp" if vista == "importados" else "todos", estado),
                   columnas=[("id", "ID", ""), ("plan", "Nombre", "link"), ("tv", "TV", "lbl"), ("descarga", "Descarga Kbps", "num"),
                             ("subida", "Subida Kbps", "num"), ("costo", "Precio", "soles"), ("activos", "Activos", "badge"),
                             ("suspendidos", "Suspendidos", "badge2")],
                   url_nuevo="/planes/nuevo", url_editar="/planes/{id}", modal_tam="lg", sin_modal_editar=True,
                   url_eliminar="/planes/{id}/eliminar")


@r.get("/planes/nuevo")
@r.get("/planes/{pid:int}")
def internet_form(request: Request, pid: int = 0):
    v = dict(fila("SELECT * FROM perfiles WHERE id=:i", i=pid) or {}) if pid else {
        "impuesto": "18", "prioridad": "8", "limitat": "10", "reuso": "1", "api": "1", "is_disabled": "0", "id_mikrotik": "0"}
    from . import provision as _pv
    _pv.tabla_plan()
    ex = fila("SELECT vel_en, corto, con_tv FROM iw_plan_extra WHERE perfil_id=:i", i=pid) if pid else None
    v["vel_en"], v["corto"] = (ex or {}).get("vel_en") or "mikrotik", (ex or {}).get("corto") or ""
    from .contrato_inventa import plan_tv
    v["con_tv"] = plan_tv(pid, v.get("plan") or "") if pid else False
    if pid and v:
        sub, _, baj = (v.get("velocidad") or "/").partition("/")
        v["descarga"], v["subida"] = baj.replace("K", ""), sub.replace("K", "")
    if not pid:  # «Nuevo Perfil» de MikroWISP: una sola ventana (las pestañas son para Editar)
        from . import promociones
        return _pagina(request, "plan_nuevo.html", v=v, prioridad=PRIORIDAD, promo=request.query_params.get("promo") == "1",
                       tipos=promociones.TIPOS, routers=[(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")])
    usos = valor("SELECT COUNT(*) FROM tblservicios WHERE idperfil=:i", i=pid) if pid else 0
    nota = f"Este plan lo usan {usos} servicios. Cambiar el precio aquí no cambia el costo ya asignado a cada servicio." if usos else ""
    routers = [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    sel = [x for x in str(v.get("id_mikrotik") or "0").split(",") if x and x != "0"]
    from . import promociones
    promo = promociones.del_plan(pid)
    return _pagina(request, "plan_internet.html", v=v, routers=routers, sel_routers=sel, prioridad=PRIORIDAD, nota=nota,
                   promo=promo, tipos=promociones.TIPOS,
                   promo_usos=valor("SELECT COUNT(*) FROM iw_servicio_promo WHERE promo_id=:p", p=promo["id"]) if promo else 0)


@r.post("/planes/nuevo")
@r.post("/planes/{pid:int}")
async def internet_guardar(request: Request, pid: int = 0):
    txt_olt = ""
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
        es_promo = form.get("es_promo") == "1" and not pid
        for k in ("promo_tipo", "promo_valor", "promo_meses", "promo_permanencia", "promo_hasta", "promo_activo", "es_promo_edit"):
            d.pop(k, None)
        promo = {}
        if es_promo:
            for k in ("promo_tipo", "promo_valor", "promo_meses", "promo_permanencia", "promo_hasta"):
                d.pop(k, None)
            promo = {"tipo": form.get("promo_tipo") or "precio", "valor": form.get("promo_valor") or "0",
                     "meses": int(form.get("promo_meses") or 0),
                     "permanencia": __import__("inventawisp.promociones", fromlist=["x"]).validar_permanencia(form.get("promo_permanencia")),
                     "vigente_hasta": form.get("promo_hasta") or None}
            if promo["meses"] < 1:
                raise ValueError("Los meses de promoción deben ser 1 o más")
        import re as _re
        vel_en = "olt" if form.get("vel_en") == "olt" else "mikrotik"
        corto = _re.sub(r"[^A-Za-z0-9_-]", "", str(form.get("corto") or ""))[:40]
        d.pop("vel_en", None)
        d.pop("corto", None)
        if corto and not str(d.get("profile") or "").strip():
            d["profile"] = provision_prefijo() + corto  # Julio 19/12: perfil automático invISP_profile_<NombreCorto>
        if vel_en == "olt" and not str(d.get("profile") or "").strip():
            raise ValueError("Con velocidad en la OLT pon un nombre corto (o un Profile) para el perfil PPP sin límite")
        if not pid:
            d = crud.completar("perfiles", d)
        pid = crud.guardar("perfiles", "id", pid, d)
        from . import provision as _pv
        _pv.tabla_plan()
        from sqlalchemy import text as _tx
        from .db import engine as _en
        with _en.begin() as c:
            c.execute(_tx("INSERT INTO iw_plan_extra (perfil_id, vel_en, corto) VALUES (:p,:v,:c) ON DUPLICATE KEY UPDATE vel_en=VALUES(vel_en), corto=VALUES(corto)"),
                      {"p": pid, "v": vel_en, "c": corto})
            if form.get("con_tv_x"):
                c.execute(_tx("UPDATE iw_plan_extra SET con_tv=:t WHERE perfil_id=:p"), {"t": 1 if form.get("con_tv") else 0, "p": pid})
        txt_olt = ""
        if vel_en == "olt":  # Julio 19/12: el perfil de velocidad se crea en InventaOLT al guardar el plan; el técnico no toca la velocidad
            from . import olt as _olt
            txt_olt = _olt.asegurar_perfiles_plan(d.get("velocidad", ""))
        if es_promo:
            crud.guardar("iw_promociones", "id", 0, {"nombre": d["plan"], "idperfil": pid, "es_plan": 1, "activo": 1,
                                                    "descripcion": d.get("descripcion", ""), **promo})
        elif form.get("es_promo_edit") == "1":
            from . import promociones
            pr = promociones.del_plan(pid)
            if pr:
                if int(form.get("promo_meses") or 0) < 1:
                    raise ValueError("Los meses de promoción deben ser 1 o más")
                crud.guardar("iw_promociones", "id", pr["id"], {
                    "nombre": d["plan"], "tipo": form.get("promo_tipo") or "precio", "valor": form.get("promo_valor") or "0",
                    "meses": int(form.get("promo_meses") or 1), "permanencia": promociones.validar_permanencia(form.get("promo_permanencia")),
                    "vigente_hasta": form.get("promo_hasta") or None, "activo": 1 if form.get("promo_activo") else 0,
                    "descripcion": d.get("descripcion", "")})
        from sqlalchemy import text as _t
        from .db import engine as _e
        with _e.begin() as c:
            if nuevo_precio:
                c.execute(_t("UPDATE tblservicios SET costo=:c WHERE idperfil=:i"), {"c": d["costo"], "i": pid})
            if nueva_desc:
                c.execute(_t("UPDATE tblservicios SET descripcion=:d WHERE idperfil=:i"), {"d": d.get("descripcion", ""), "i": pid})
    except Exception as e:  # noqa: BLE001
        return _ir(f"/planes/{pid or 'nuevo'}", error=str(e))
    return _ir("/planes" + ("?vista=promo" if form.get("es_promo") == "1" or form.get("es_promo_edit") == "1" else ""),
               ok="Plan guardado" + (f". {txt_olt}" if txt_olt else ""))


def provision_prefijo() -> str:
    from .provision import PREFIJO
    return PREFIJO


@r.post("/planes/{pid:int}/aplicar-perfil")
def internet_aplicar_perfil(request: Request, pid: int):
    """Crea o ajusta el perfil invISP_ del plan en los routers con alta automática (lo pulsa el administrador)."""
    from . import provision
    txt = provision.aplicar_perfil_plan(pid)
    crud.log(0, int((request.state.op or {}).get("id") or 0), f"Perfil del plan {pid} aplicado en routers | {txt}")
    return _ir(f"/planes/{pid}", ok=txt)


@r.post("/planes/{pid:int}/eliminar")
def internet_eliminar(pid: int):
    n = valor("SELECT COUNT(*) FROM tblservicios WHERE idperfil=:i", i=pid)
    if n:
        return _ir("/planes", error=f"No se puede eliminar: {n} servicios usan este plan")
    crud.eliminar("perfiles", "id", pid)
    from sqlalchemy import text as _t
    from .db import engine as _e
    with _e.begin() as c:
        c.execute(_t("DELETE FROM iw_promociones WHERE idperfil=:i AND es_plan=1"), {"i": pid})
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
    """«Agregar servicio de forma masiva» como MikroWISP: queda como cargo recurrente que se cobra en la próxima factura."""
    pr = fila("SELECT id, producto, costo FROM productos WHERE id=:i", i=pid)
    pops = [("0", "Cualquiera")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    perfiles = [("0", "Cualquiera")] + [(str(x["id"]), x["plan"]) for x in filas("SELECT id, plan FROM perfiles ORDER BY id")]
    from .clientes import TIPOS_PAGO
    g = [("", [
        Campo("nodo", "Router", "select", pops), Campo("perfil", "Servicio Internet", "select", perfiles),
        Campo("estado", "Estado del cliente", "select", [("ACTIVO", "Activos"), ("SUSPENDIDO", "Suspendidos")]),
        Campo("totalcuota", "Tipo de pago", "select", TIPOS_PAGO), Campo("monto", "Monto", "numero", requerido=True, placeholder="100")])]
    return _pagina(request, "form.html", titulo="Agregar servicio de forma masiva", grupos=g, apilado=True, nota_plana=True,
                   valores={"monto": pr["costo"] if pr else "", "estado": "ACTIVO"}, volver="/planes/otros", boton="Agregar servicio",
                   nota="<b>Notas:</b> Se va agregar un servicio de forma masiva a los clientes según el filtro utilizado, el servicio Agregado "
                        "será facturado en la próxima factura del cliente(Nueva factura).")


@r.post("/planes/otros/{pid:int}/masivo")
async def otros_masivo_guardar(request: Request, pid: int):
    from datetime import date as _d
    from . import crud as _crud
    f = await request.form()
    pr = fila("SELECT id, producto, costo FROM productos WHERE id=:i", i=pid)
    if not pr:
        return _ir("/planes/otros", error="Servicio no encontrado")
    cond, p = ["u.estado=:e"], {"e": f.get("estado") or "ACTIVO"}
    if int(f.get("nodo") or 0):
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.nodo=:n)"); p["n"] = int(f.get("nodo"))
    if int(f.get("perfil") or 0):
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.idperfil=:pf AND s.tiposervicio='internet')"); p["pf"] = int(f.get("perfil"))
    ids = [x["id"] for x in filas(f"SELECT u.id FROM usuarios u WHERE {' AND '.join(cond)}", **p)]
    tc = int(f.get("totalcuota") or 1)
    hoy = _d.today().isoformat()
    for cid in ids:
        _crud.guardar("alquileres", "id", 0, _crud.completar("alquileres", {
            "userid": cid, "fechaingreso": hoy, "fechaproxima": hoy, "productoid": pid, "ciclo": 0, "tipoa": "mensual" if tc == 0 else "cuotas",
            "totalcuota": tc, "ncuota": 0, "monto": f.get("monto") or pr["costo"] or 0, "state": "activo", "idinstall": 0}))
    return _ir("/planes/otros", ok=f"Servicio '{pr['producto']}' agregado a {len(ids)} clientes. Se cobrará en su próxima factura.")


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
