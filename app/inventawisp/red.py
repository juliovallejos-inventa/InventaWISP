"""Gestión de Red: Routers, Redes IPv4, Monitoreo (emisores), Cajas NAP, Tráfico y SmartOLT.

Las pantallas leen y guardan en la base (copia de Mikrowisp6). Ninguna acción se conecta
todavía a los MikroTik: la conexión en vivo (API) se habilita cuando Julio lo apruebe.
"""
import ipaddress
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from . import crud
from .crud import Campo
from .db import fila, filas, valor

r = APIRouter()

SEGURIDAD = [("0", "Ninguno / Accounting API"), ("1", "PPP / Accounting API"), ("2", "Hotspot / Accounting API"),
             ("4", "PPP / Accounting Radius"), ("3", "Hotspot / Accounting Radius")]
SEGURIDAD2 = [("0", "Ninguno"), ("1", "Amarre de IP y Mac"), ("2", "DHCP Leases"), ("3", "IP Binding"),
              ("4", "Amarre de IP y Mac + DHCP Leases")]
VELOCIDAD = [("queues", "Colas Simples (Estáticas)"), ("pcq", "PCQ + Addresslist"),
             ("profile", "Colas simples (Dinámicas)"), ("lease", "DHCP Lease (Colas simples Dinámicas)"),
             ("ninguno", "Ninguno")]
FLOW = [("0", "Accounting (RouterOS V6.x)"), ("1", "Traffic Flow (RouterOS V6x,V7.x)")]

CAMPOS_ROUTER = [
    ("Datos del router", [
        Campo("nodo", "Nombre del ruteador", requerido=True),
        Campo("modelo", "Modelo"),
        Campo("coordenadas", "Coordenadas", ayuda="Latitud,Longitud"),
        Campo("ip", "Ip ruteador", requerido=True, ayuda="IP o IP:puerto de acceso"),
    ]),
    ("Seguridad y control de velocidad", [
        Campo("seguridad", "Seguridad", "select", SEGURIDAD),
        Campo("seguridad2", "Seguridad adicional", "select", SEGURIDAD2),
        Campo("velocidad", "Control de velocidad", "select", VELOCIDAD),
        Campo("flow", "Tráfico", "select", FLOW),
    ]),
    ("Radius", [
        Campo("ip_radius", "IP Radius", ayuda="IP con la que el router llega al servidor Radius"),
        Campo("secret_radius", "Contraseña Radius", "clave"),
    ]),
    ("API MikroTik", [
        Campo("user", "Usuario API", "clave", ayuda="MikroWISP lo guarda cifrado; escribe uno nuevo solo si lo cambias"),
        Campo("pass", "Contraseña API", "clave"),
        Campo("port_api", "Puerto API"),
        Campo("api_ssl", "API SSL", "select", [("", "No"), ("on", "Sí")]),
    ]),
]


def _todos(grupos):
    return [c for _, cs in grupos for c in cs]


def _msg(url, ok="", error=""):
    return RedirectResponse(url + ("?ok=" + quote(ok) if ok else "") + ("?error=" + quote(error) if error else ""),
                            status_code=303)


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""), **ctx)


# ---------------------------------------------------------------- Routers
def _subtitulo(seg, vel):
    s_ = {"0": "", "1": "PPPoe", "2": "Hotspot", "3": "Hotspot Radius", "4": "PPPoe Radius"}.get(str(seg), "")
    v_ = {"queues": "Colas Simples Estáticas", "pcq": "PCQ + Addresslist", "profile": "Colas simples Dinámicas",
          "lease": "DHCP Lease", "ninguno": ""}.get(vel or "", "")
    return " + ".join(x for x in (s_, v_) if x)


@r.get("/red/routers")
def routers(request: Request):
    lista = filas(
        "SELECT sv.id, sv.nodo, sv.ip, sv.modelo, sv.version, sv.estado, sv.mantenimiento, sv.seguridad, sv.velocidad, "
        " (SELECT COUNT(*) FROM tblservicios s WHERE s.nodo=sv.id) clientes FROM server sv ORDER BY sv.nodo")
    for x in lista:
        x["nombre_html"] = (f'<a href="/red/routers/{x["id"]}">{x["nodo"]}</a><br>'
                            f'<small style="color:#e69a28">{_subtitulo(x["seguridad"], x["velocidad"])}</small>')
        x["estado_color"] = "#43a047" if x["estado"] == "CONECTADO" else "#e05545"
        if int(x["mantenimiento"] or 0):
            x["estado"], x["estado_color"] = "MANTENIMIENTO", "#e69a28"
    return _pagina(request, "lista.html", titulo="Lista de Router", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("nombre_html", "Nombre", "html"), ("ip", "IP", ""), ("modelo", "Modelo", ""),
                             ("version", "Versión", ""), ("clientes", "Clientes", "badge"), ("estado", "Estado", "lbl")],
                   url_nuevo="/red/routers/nuevo", url_editar="/red/routers/{id}", url_eliminar="/red/routers/{id}/eliminar",
                   acciones=[{"url": "/red/routers/{id}/mantenimiento", "titulo": "Activar/Desactivar modo mantenimiento",
                              "icono": "fa-solid fa-screwdriver-wrench"}],
                   nota="Estado y versión según el último registro de MikroWISP. Reparar router y la información en vivo "
                        "se activan con la conexión a los MikroTik.")


CAMPOS_NUEVO = [("Nuevo Router", [Campo("nodo", "Nombre", requerido=True), Campo("ip", "IP Mikrotik", requerido=True,
                                                                                 ayuda="Ip o url de conexión (IP:puerto)"),
                                  Campo("user", "Usuario Mikrotik"), Campo("pass", "Contraseña Mikrotik", "clave")])]


@r.get("/red/routers/nuevo")
def router_nuevo(request: Request):
    return _pagina(request, "form.html", titulo="Nuevo Router", grupos=CAMPOS_NUEVO, valores={}, volver="/red/routers")


@r.post("/red/routers/nuevo")
async def router_nuevo_guardar(request: Request):
    try:
        d = crud.valores_form(_todos(CAMPOS_NUEVO), await request.form())
        d.update(seguridad="1", seguridad2="0", velocidad="profile", flow="1", port_api="8728", estado="", version="")
        nid = crud.guardar("server", "id", 0, crud.completar("server", d))
    except Exception as e:  # noqa: BLE001
        return _msg("/red/routers/nuevo", error=str(e))
    return _msg(f"/red/routers/{nid}", ok="Router registrado")


@r.get("/red/routers/{rid:int}")
def router_ver(request: Request, rid: int, tab: str = "datos"):
    v = fila("SELECT * FROM server WHERE id=:i", i=rid)
    if not v:
        return _msg("/red/routers", error="Router no encontrado")
    d = {}
    if tab == "bloqueo":
        d["reglas"] = filas("SELECT id, ip, valor, estado, tipo FROM firewall WHERE nodo=:i ORDER BY id DESC", i=rid)
    elif tab == "log":
        d["log"] = filas("SELECT id, fechalog, log FROM logsistema WHERE id > (SELECT MAX(id) - 150000 FROM logsistema) "
                         "AND (log LIKE :n OR log LIKE :ip) ORDER BY id DESC LIMIT 300",
                         n=f"%{v['nodo']}%", ip=f"%{(v['ip'] or '').split(':')[0]}%")
    ipv = valor("SELECT valor FROM iw_ajustes WHERE clave=:k", k=f"router_{rid}_ipvisitadas") if tab == "datos" else ""
    return _pagina(request, "router.html", v=v, tab=tab, d=d, ipvisitadas=ipv == "on", SEGURIDAD=SEGURIDAD,
                   SEGURIDAD2=SEGURIDAD2, VELOCIDAD=VELOCIDAD, FLOW=FLOW)


@r.post("/red/routers/{rid:int}")
async def router_guardar(request: Request, rid: int):
    form = await request.form()
    campos = [Campo("nodo", "Nombre Router", requerido=True), Campo("coordenadas", "Ubicación"),
              Campo("ip", "IP / Host", requerido=True), Campo("seguridad", "Seguridad"), Campo("seguridad2", "Seguridad alterna"),
              Campo("secret_radius", "Radius Secret"), Campo("ip_radius", "Radius NAS IP"),
              Campo("user", "Usuario (API)", "clave"), Campo("pass", "Contraseña (API)", "clave"),
              Campo("flow", "Registro de tráfico"), Campo("velocidad", "Control Velocidad")]
    try:
        crud.guardar("server", "id", rid, crud.valores_form(campos, form))
        from sqlalchemy import text as _t
        from .db import engine as _e
        with _e.begin() as c:
            c.execute(_t("REPLACE INTO iw_ajustes (clave, valor) VALUES (:k, :v)"),
                      {"k": f"router_{rid}_ipvisitadas", "v": "on" if form.get("ipvisitadas") else ""})
    except Exception as e:  # noqa: BLE001
        return _msg(f"/red/routers/{rid}", error=str(e))
    return _msg(f"/red/routers/{rid}", ok="Cambios guardados")


@r.post("/red/routers/{rid:int}/eliminar")
def router_eliminar(rid: int):
    n = fila("SELECT COUNT(*) n FROM tblservicios WHERE nodo=:i", i=rid)["n"]
    if n:
        return _msg("/red/routers", error=f"No se puede eliminar: tiene {n} servicios asignados")
    crud.eliminar("server", "id", rid)
    return _msg("/red/routers", ok="Router eliminado")


@r.get("/red/routers/{rid:int}/mantenimiento")
def router_mantenimiento(rid: int):
    from sqlalchemy import text as _t
    from .db import engine as _e
    with _e.begin() as c:
        c.execute(_t("UPDATE server SET mantenimiento=IF(mantenimiento=1,0,1) WHERE id=:i"), {"i": rid})
    m = fila("SELECT nodo, mantenimiento FROM server WHERE id=:i", i=rid)
    return _msg("/red/routers", ok=f"{m['nodo']}: modo mantenimiento {'activado' if int(m['mantenimiento']) else 'desactivado'}")


@r.post("/red/routers/{rid:int}/bloqueo")
async def bloqueo_nuevo(request: Request, rid: int):
    form = await request.form()
    host, val = (form.get("host") or "").strip(), (form.get("valor") or "").strip()
    if not host or not val:
        return _msg(f"/red/routers/{rid}?tab=bloqueo", error="Completa Nombre/Host e IP/Layer 7")
    from sqlalchemy import text as _t
    from .db import engine as _e
    with _e.begin() as c:
        c.execute(_t("INSERT INTO firewall (ip, valor, estado, nodo, tipo) VALUES (:h, :v, 'pendiente', :n, :t)"),
                  {"h": host[:150], "v": val, "n": rid, "t": int(form.get("tipo") or 0)})
    return RedirectResponse(f"/red/routers/{rid}?tab=bloqueo&ok=" + quote("Regla registrada (se aplicará en el MikroTik al activar la conexión)"), status_code=303)


@r.post("/red/routers/{rid:int}/bloqueo/{fid:int}/eliminar")
def bloqueo_eliminar(rid: int, fid: int):
    crud.eliminar("firewall", "id", fid)
    return RedirectResponse(f"/red/routers/{rid}?tab=bloqueo&ok=" + quote("Regla eliminada"), status_code=303)


# ---------------------------------------------------------------- Redes IPv4
def _red(x):
    try:
        return ipaddress.ip_network(f"{x['red']}/{x['cidr']}", strict=False)
    except ValueError:
        return None


def _ips_usadas():
    out = []
    for s in filas("SELECT ip FROM tblservicios WHERE ip<>''"):
        for p in str(s["ip"]).replace(" ", "").split(","):
            try:
                out.append(ipaddress.ip_address(p.split("/")[0]))
            except ValueError:
                pass
    return out


@r.get("/red/ipv4")
def redes(request: Request):
    usadas = _ips_usadas()
    lista = filas("SELECT i.id, i.nombre, i.red, i.cidr, i.tipo, i.host, sv.nodo router FROM ipv4 i "
                  "LEFT JOIN server sv ON sv.id=i.nodo ORDER BY i.nodo, i.id")
    for x in lista:
        n = _red(x)
        total = max((n.num_addresses - 2) if n else int(x["host"] or 0), 1)
        uso = sum(1 for ip in usadas if n and ip in n)
        pct = round(uso * 100 / total)
        color = "#00acac" if pct < 70 else ("#f59c1a" if pct < 90 else "#ff5b57")
        x["uso"] = (f'<div style="background:#e9ecef;border-radius:3px;height:14px;width:140px;display:inline-block;'
                    f'vertical-align:middle"><div style="width:{min(pct,100)}%;height:14px;background:{color};border-radius:3px">'
                    f'</div></div> <small>{uso}/{total}</small>')
        x["tipo_txt"] = "PPP/Hotspot (Pool)" if int(x["tipo"] or 0) == 0 else "Estática"
    return _pagina(request, "lista.html", titulo="Redes IPv4", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("nombre", "Nombre", "link"), ("red", "Red", ""), ("uso", "Uso IPs", "html"),
                             ("cidr", "CIDR", ""), ("router", "Router", ""), ("tipo_txt", "Tipo", "")],
                   url_nuevo="/red/ipv4/nuevo", url_editar="/red/ipv4/{id}", url_eliminar="/red/ipv4/{id}/eliminar",
                   acciones=[{"url": "/red/ipv4/{id}/detalle", "titulo": "Detalles de Red", "icono": "fa-solid fa-list"}])


def _campos_red():
    return [("Red", [
        Campo("nombre", "Nombre", requerido=True),
        Campo("nodo", "Router", "select", [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]),
        Campo("red", "Red", requerido=True, ayuda="Ej. 10.10.0.0"),
        Campo("cidr", "CIDR", "select", [(str(i), f"/{i}") for i in range(16, 31)]),
        Campo("tipo", "Tipo", "select", [("0", "PPP/Hotspot (Pool)"), ("1", "Estática")]),
    ])]


@r.get("/red/ipv4/{nid:int}")
@r.get("/red/ipv4/nuevo")
def red_form(request: Request, nid: int = 0):
    v = fila("SELECT * FROM ipv4 WHERE id=:i", i=nid) if nid else {"cidr": "24", "tipo": "0"}
    return _pagina(request, "form.html", titulo="Editar red" if nid else "Nueva red IPv4", grupos=_campos_red(),
                   valores=v, volver="/red/ipv4")


@r.post("/red/ipv4/{nid:int}")
@r.post("/red/ipv4/nuevo")
async def red_guardar(request: Request, nid: int = 0):
    try:
        datos = crud.valores_form(_todos(_campos_red()), await request.form())
        n = ipaddress.ip_network(f"{datos['red']}/{datos['cidr']}", strict=False)
        datos["red"] = str(n.network_address)
        datos["host"] = n.num_addresses - 2
        subred = list(n.subnets(new_prefix=24)) if n.prefixlen < 24 else [n]
        datos["rangos"] = ",".join(str(s.network_address) for s in subred)
        nid = crud.guardar("ipv4", "id", nid, datos)
    except Exception as e:  # noqa: BLE001
        return _msg(f"/red/ipv4/{nid or 'nuevo'}", error=str(e))
    return _msg("/red/ipv4", ok="Red guardada")


@r.post("/red/ipv4/{nid:int}/eliminar")
def red_eliminar(nid: int):
    crud.eliminar("ipv4", "id", nid)
    return _msg("/red/ipv4", ok="Red eliminada")


@r.get("/red/ipv4/{nid:int}/detalle")
def red_detalle(request: Request, nid: int):
    x = fila("SELECT * FROM ipv4 WHERE id=:i", i=nid)
    n = _red(x) if x else None
    if not n:
        return _msg("/red/ipv4", error="Red no válida")
    uso = {}
    for s in filas("SELECT s.ip, s.pppuser, u.id uid, u.nombre, u.estado FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.ip<>''"):
        for p in str(s["ip"]).replace(" ", "").split(","):
            try:
                ip = ipaddress.ip_address(p.split("/")[0])
            except ValueError:
                continue
            if ip in n:
                uso[ip] = s
    lista = []
    for ip in list(n.hosts())[:1024]:
        s = uso.get(ip)
        lista.append({"ip": str(ip), "cliente": f'<a href="/clientes/{s["uid"]}">{s["nombre"]}</a>' if s else "",
                      "pppuser": s["pppuser"] if s else "", "estado": s["estado"] if s else "LIBRE",
                      "estado_color": None if s else "#b6c2c9"})
    return _pagina(request, "lista.html", titulo=f"Detalles de red · {x['nombre']} ({n})", pk="ip", filas=lista,
                   columnas=[("ip", "IP", ""), ("cliente", "Cliente", "html"), ("pppuser", "User PPP", ""), ("estado", "Estado", "lbl")])


# ---------------------------------------------------------------- Monitoreo y Cajas NAP
CAMPOS_EMISOR = [("Equipo", [
    Campo("nombre", "Nombre", requerido=True), Campo("equipo", "Equipo / modelo"), Campo("ip", "IP", requerido=True),
    Campo("port_web", "Puerto web"), Campo("user", "Usuario"), Campo("password", "Contraseña", "clave"),
    Campo("lglt", "Coordenadas", ayuda="Latitud,Longitud"), Campo("direccion", "Dirección"),
    Campo("snmp_comunidad", "Comunidad SNMP"), Campo("correos", "Correos de alerta"), Campo("telefonos", "Teléfonos de alerta"),
])]
CAMPOS_NAP = [("Caja NAP", [
    Campo("descripcion", "Nombre", requerido=True), Campo("ubicacion", "Ubicación"),
    Campo("coordenadas", "Coordenadas", ayuda="Latitud,Longitud"), Campo("puertos", "Puertos", "numero"),
    Campo("puertoinicio", "Primer puerto", "select", [("1", "1"), ("0", "0")]), Campo("detalles", "Detalles", "area"),
])]


@r.get("/red/monitoreo")
def emisores(request: Request):
    lista = filas("SELECT id, nombre, equipo, ip, estado FROM emisores ORDER BY id")
    for x in lista:
        x["estado"] = "ONLINE" if int(x["estado"] or 0) == 1 else "OFFLINE"
        x["estado_color"] = "#00acac" if x["estado"] == "ONLINE" else "#ff5b57"
    return _pagina(request, "lista.html", titulo="Monitoreo", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("nombre", "Nombre", "link"), ("equipo", "Equipo", ""), ("ip", "IP", ""),
                             ("estado", "Estado", "lbl")],
                   url_nuevo="/red/monitoreo/nuevo", url_editar="/red/monitoreo/{id}", url_eliminar="/red/monitoreo/{id}/eliminar",
                   nota="El ping/SNMP periódico a estos equipos se activará con la conexión a la red.")


@r.get("/red/nap")
def naps(request: Request):
    lista = filas("SELECT n.id, n.descripcion, n.ubicacion, n.coordenadas, n.puertos, "
                  "(SELECT COUNT(*) FROM tblservicios s WHERE s.idnap=n.id) usados FROM nap n ORDER BY n.id")
    for x in lista:
        x["detalle"] = f"{x['usados']} de {x['puertos']} puertos usados"
    return _pagina(request, "lista.html", titulo="Cajas NAP", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("descripcion", "Nombre", "link"), ("ubicacion", "Ubicación", ""),
                             ("coordenadas", "Coordenadas", ""), ("puertos", "Puertos", ""), ("detalle", "Detalles", "")],
                   url_nuevo="/red/nap/nuevo", url_editar="/red/nap/{id}", url_eliminar="/red/nap/{id}/eliminar")


for _ruta, _tabla, _campos, _tit in [("monitoreo", "emisores", CAMPOS_EMISOR, "equipo de monitoreo"),
                                     ("nap", "nap", CAMPOS_NAP, "caja NAP")]:
    def _hacer(ruta=_ruta, tabla=_tabla, campos=_campos, tit=_tit):
        @r.get(f"/red/{ruta}/{{iid:int}}")
        @r.get(f"/red/{ruta}/nuevo")
        def _form(request: Request, iid: int = 0):
            v = fila(f"SELECT * FROM {tabla} WHERE id=:i", i=iid) if iid else {}
            return _pagina(request, "form.html", titulo=("Editar " if iid else "Nuevo ") + tit, grupos=campos,
                           valores=v, volver=f"/red/{ruta}")

        @r.post(f"/red/{ruta}/{{iid:int}}")
        @r.post(f"/red/{ruta}/nuevo")
        async def _guardar(request: Request, iid: int = 0):
            try:
                datos = crud.valores_form(_todos(campos), await request.form())
                crud.guardar(tabla, "id", iid, datos)
            except Exception as e:  # noqa: BLE001
                return _msg(f"/red/{ruta}/{iid or 'nuevo'}", error=str(e))
            return _msg(f"/red/{ruta}", ok="Guardado")

        @r.post(f"/red/{ruta}/{{iid:int}}/eliminar")
        def _eliminar(iid: int):
            crud.eliminar(tabla, "id", iid)
            return _msg(f"/red/{ruta}", ok="Eliminado")
    _hacer()


# ---------------------------------------------------------------- Tráfico y SmartOLT
@r.get("/red/trafico")
def trafico(request: Request, pop: int = 0):
    cond, p = "", {}
    if pop:
        cond, p = "AND s.nodo=:pop", {"pop": pop}
    lista = filas(
        "SELECT r.username, u.id uid, u.nombre, r.framedipaddress ip, r.acctstarttime inicio, r.acctstoptime fin, "
        " ROUND(r.acctoutputoctets/1048576) bajada, ROUND(r.acctinputoctets/1048576) subida, r.callingstationid mac, "
        " r.nasipaddress nas FROM (SELECT * FROM radacct ORDER BY radacctid DESC LIMIT 2000) r "
        "LEFT JOIN tblservicios s ON s.pppuser=r.username "
        f"LEFT JOIN usuarios u ON u.id=s.idcliente WHERE 1=1 {cond} ORDER BY r.radacctid DESC LIMIT 200", **p)
    for x in lista:
        x["cliente"] = f'<a href="/clientes/{x["uid"]}">{x["nombre"]}</a>' if x["uid"] else ""
    pops = filas("SELECT id, nodo FROM server ORDER BY id")
    filtros = ('<label>Router <select class="f" name="pop"><option value="0">Cualquiera</option>' +
               "".join(f'<option value="{x["id"]}" {"selected" if x["id"] == pop else ""}>{x["nodo"]}</option>' for x in pops) +
               "</select></label>")
    return _pagina(request, "lista.html", titulo="Tráfico (últimas sesiones registradas)", pk="username", filas=lista,
                   columnas=[("cliente", "Cliente", "html"), ("ip", "IP", ""), ("bajada", "Descarga MB", "num"),
                             ("subida", "Subida MB", "num"), ("username", "User PPP", ""), ("inicio", "Inicio", ""),
                             ("fin", "Fin", ""), ("mac", "MAC", ""), ("nas", "Router", "")], filtros=filtros,
                   nota="Muestra las sesiones guardadas en radacct (MikroWISP dejó de registrarlas en nov-2023). "
                        "El tráfico en vivo llegará con la conexión a los MikroTik o con la migración a RADIUS.")


@r.get("/red/smartolt")
def smartolt():
    return RedirectResponse("https://10.240.0.21", status_code=303)
