"""Gestión de Red: Routers, Redes IPv4, Monitoreo (emisores), Cajas NAP, Tráfico y SmartOLT.

Las pantallas leen y guardan en la base (copia de Mikrowisp6). Ninguna acción se conecta
todavía a los MikroTik: la conexión en vivo (API) se habilita cuando Julio lo apruebe.
"""
import ipaddress
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from markupsafe import Markup
from sqlalchemy import text

from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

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
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + (sep + "ok=" + quote(ok) if ok else "") + (sep + "error=" + quote(error) if error else ""),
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
        "SELECT sv.id, sv.nodo, sv.ip, sv.port_web, sv.modelo, sv.version, sv.estado, sv.mantenimiento, sv.seguridad, sv.velocidad, "
        " (SELECT COUNT(*) FROM tblservicios s WHERE s.nodo=sv.id) clientes FROM server sv ORDER BY sv.nodo")
    for x in lista:
        x["nombre_html"] = (f'<a href="/red/routers/{x["id"]}">{x["nodo"]}</a><br>'
                            f'<small style="color:#b86e00;white-space:nowrap">{_subtitulo(x["seguridad"], x["velocidad"])}</small>')
        x["estado_color"] = "#43a047" if x["estado"] == "CONECTADO" else "#e05545"
        if int(x["mantenimiento"] or 0):
            x["estado"], x["estado_color"] = "MANTENIMIENTO", "#e69a28"
    return _pagina(request, "lista.html", titulo="Routers de clientes (Inventa ISP)", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("nombre_html", "Nombre", "html"), ("ip", "IP", ""), ("port_web", "Puerto web", ""), ("modelo", "Modelo", ""),
                             ("version", "Versión", ""), ("clientes", "Clientes", "badge"), ("estado", "Estado", "lbl")],
                   url_nuevo="/red/routers/nuevo", url_editar="/red/routers/{id}", sin_modal_editar=True, url_eliminar="/red/routers/{id}/eliminar",
                   acciones=[{"js": "accionRouter('reparar',{id})", "titulo": "Reparar Router", "icono": "fa-solid fa-wrench"},
                             {"js": "accionRouter('proteger',{id})", "titulo": "Proteger Router (Bloquea el acceso externo del webproxy y DNS caché)",
                              "icono": "fa-solid fa-shield-halved"},
                             {"url": "/red/routers/{id}/mantenimiento", "titulo": "Activar/Desactivar modo mantenimiento",
                              "icono": "fa-solid fa-screwdriver-wrench"},
                             {"url": "/red/routers/comandos-api?router={id}", "titulo": "Comandos para habilitar la API en el MikroTik",
                              "icono": "fa-solid fa-terminal", "modal": "lg"}],
                   barra='<a class="btn" href="/red/routers/comandos-api" data-modal="lg"><i class="fa-solid fa-circle-info"></i> Comandos de API</a>',
                   nota="Estado: se revisa cada minuto (con 3 fallas seguidas queda DESCONECTADO y avisa por la campana, Telegram y SMS). "
                        "Versión y modelo: se leen del router cada hora. <b>Reparar</b> primero muestra lo que haría y solo escribe al confirmar. "
                        "<b>Proteger</b> instala 3 reglas de bloqueo del web-proxy y DNS desde la WAN en los routers autorizados.",
                   pie=_tabla_respaldo() + _DIALOGO_ROUTER)


def _tabla_respaldo() -> str:
    """Segundo grupo de la lista: routers que solo se respaldan (no tienen clientes)."""
    from html import escape as e
    from . import mikrotik as _mk
    _mk.tabla_respaldo()
    filas_ = filas("SELECT * FROM iw_routers_respaldo ORDER BY nombre")
    cuerpo = "".join(
        f'<tr><td>{x["id"]}</td><td><a href="/red/routers/respaldo/{x["id"]}">{e(x["nombre"])}</a>'
        f'{"<br><small style=color:#707478>" + e(x["notas"]) + "</small>" if x["notas"] else ""}</td>'
        f'<td>{e(x["ip"])}</td><td>{x["puerto"]}{" (SSL)" if x["usar_ssl"] else ""}</td><td>{e(x["modelo"] or "")}</td><td>{e(x["version"] or "")}</td>'
        f'<td>{"Sí" if x["alertas"] else "No"}</td>'
        f'<td><span class="lbl" style="background:{"#43a047" if x["estado"] == "CONECTADO" else ("#e05545" if x["estado"] else "#b6c2c9")}">'
        f'{"PAUSADO" if not x["activo"] else (x["estado"] or "SIN PROBAR")}</span></td>'
        f'<td class="acc" style="white-space:nowrap"><form method="post" action="/red/routers/respaldo/{x["id"]}/probar" style="display:inline">'
        f'<button class="ib" title="Probar conexión"><i class="fa-solid fa-plug-circle-check"></i></button></form>'
        f'<a class="ib" href="/red/routers/respaldo/{x["id"]}" title="Editar"><i class="fa-regular fa-pen-to-square"></i></a>'
        f'<a class="ib" href="/red/routers/comandos-api?respaldo={x["id"]}" data-modal="lg" title="Comandos para habilitar la API en el MikroTik"><i class="fa-solid fa-terminal"></i></a>'
        f'<form method="post" action="/red/routers/respaldo/{x["id"]}/eliminar" style="display:inline" onsubmit="return confirm(\'¿Quitar este router de los respaldos?\')">'
        f'<button class="ib" title="Eliminar"><i class="fa-regular fa-trash-can"></i></button></form></td></tr>' for x in filas_)
    if not cuerpo:
        cuerpo = '<tr><td colspan="9" class="c" style="color:#707478;padding:14px">Aún no hay routers solo de respaldo. Usa «Nuevo» y elige «Solo respaldo».</td></tr>'
    return ('</div></div><div class="panel" style="margin-top:20px"><div class="panel-cab azul">Routers solo para respaldo'
            '<span class="der"><a class="btn" style="height:24px" href="/red/routers/nuevo?uso=respaldo"><i class="fa-solid fa-plus"></i> Nuevo</a></span></div>'
            '<div class="panel-cuerpo"><table class="t"><tr><th>ID</th><th>Nombre</th><th>IP</th><th>Puerto API</th><th>Modelo</th><th>Versión</th>'
            f'<th>Alerta si cae</th><th>Estado</th><th></th></tr>{cuerpo}</table>'
            '<p style="font-size:12px;color:#707478;margin:8px 0 0">No tienen clientes: solo se respaldan cada día (.rsc con contraseñas y .backup sin clave, '
            'en el mismo .zip de todos los routers) y se vigilan para avisar si se caen.</p>')


_DIALOGO_ROUTER = """
<div id="dlg-rt" class="dlg-osc" hidden><div class="dlg-c"><a class="dlg-x" href="javascript:;" onclick="document.getElementById('dlg-rt').hidden=true">&times;</a>
<h2 id="dlg-t"></h2><div id="dlg-m"></div><div id="dlg-r"></div><div class="dlg-b"><button class="btn" id="dlg-ok"></button></div></div></div>
<style>.dlg-osc{position:fixed;inset:0;background:rgba(16,32,58,.96);z-index:120;display:flex;align-items:center;justify-content:center}.dlg-osc[hidden]{display:none}
.dlg-c{color:#fff;max-width:620px;text-align:center;padding:20px;position:relative}.dlg-c h2{font-weight:400;font-size:22px}.dlg-x{position:absolute;right:0;top:0;color:#fff;font-size:26px}
.dlg-b .btn{background:transparent;color:#fff;border:1px solid #fff;margin-top:16px}#dlg-r{margin-top:12px;text-align:left;font-size:12px;max-height:40vh;overflow:auto;background:rgba(255,255,255,.08);border-radius:4px}#dlg-r:empty{display:none}#dlg-r div{padding:3px 10px}</style>
<script>
const TXT_RT={reparar:['<i class="fa-solid fa-circle-question"></i> REPARAR ROUTER','<b>¿Está seguro que desea realizar esta operación?</b><br>Al iniciar esta operación Inventa ISP realizará cambios en su mikrotik según la configuración de sus planes de internet (Crear/editar Colas simples, pppoe, hotspot, etc.)<br><br><b>Esta operación puede tardar un tiempo en terminar, esperar la confirmación de finalizado.</b>','Iniciar'],
 proteger:['<i class="fa-solid fa-circle-question"></i> PROTEGER ROUTER','<b>¿Está seguro que desea realizar esta operación?</b><br>Al iniciar esta operación Inventa ISP creará reglas de DROP en su filter para proteger el webproxy y DNS caché de Mikrotik.<br><b>Las reglas instaladas apuntan con IN INTERFACE=ETHER-WAN; si no apuntan a la interface correcta puede editarlas manualmente.</b>','Instalar Reglas']};
function accionRouter(acc,id){const d=document.getElementById('dlg-rt'),t=TXT_RT[acc],b=document.getElementById('dlg-ok');document.getElementById('dlg-t').innerHTML=t[0];document.getElementById('dlg-m').innerHTML=t[1];document.getElementById('dlg-r').innerHTML='';
 b.textContent=t[2];b.disabled=false;b.style.display='';d.hidden=false;b.onclick=async()=>{b.disabled=true;b.innerHTML='<i class="fa-solid fa-spinner fa-spin"></i> Procesando...';
 const r=await (await fetch('/red/routers/'+id+'/'+acc,{method:'POST'})).json();document.getElementById('dlg-m').innerHTML='<b></b>';document.querySelector('#dlg-m b').textContent=r.salida;
 const z=document.getElementById('dlg-r');z.innerHTML='';(r.detalle||[]).forEach(x=>{const e=document.createElement('div');e.textContent=x;z.append(e)});
 if(acc==='reparar'&&r.aplicar){b.disabled=false;b.textContent='Aplicar cambios en el router';b.onclick=async()=>{if(!confirm('¿Aplicar estos cambios en el MikroTik?'))return;b.disabled=true;b.innerHTML='<i class="fa-solid fa-spinner fa-spin"></i> Aplicando...';
  const q=await (await fetch('/red/routers/'+id+'/reparar?aplicar=1',{method:'POST'})).json();document.querySelector('#dlg-m b').textContent=q.salida;z.innerHTML='';(q.detalle||[]).forEach(x=>{const e=document.createElement('div');e.textContent=x;z.append(e)});b.style.display='none'}}
 else b.style.display='none'}}
</script>"""


def _plan_reparar(rid):
    sv = fila("SELECT id, nodo, seguridad, velocidad FROM server WHERE id=:i", i=rid)
    servs = filas("SELECT s.pppuser, s.ip, s.idperfil, p.plan, p.velocidad, u.estado FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente "
                  "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.nodo=:n", n=rid)
    seg = {"0": "Ninguno", "1": "PPPoE", "2": "Hotspot", "3": "Hotspot Radius", "4": "PPPoE Radius"}.get(str(sv["seguridad"]), str(sv["seguridad"]))
    activos = sum(1 for x in servs if x["estado"] == "ACTIVO")
    susp = sum(1 for x in servs if x["estado"] == "SUSPENDIDO")
    planes = sorted({x["plan"] for x in servs if x["plan"]})
    det = [f"Router: {sv['nodo']} · Seguridad: {seg} · Control de velocidad: {sv['velocidad']}",
           f"Servicios en este router: {len(servs)} ({activos} activos, {susp} suspendidos)"]
    if str(sv["seguridad"]) in ("1", "4"):
        det.append(f"PPP > Secrets: crear/actualizar {len(servs)} usuarios PPPoE con su contraseña, perfil y Remote Address (IP fija)")
    if (sv["velocidad"] or "") in ("queues", "profile", "pcq"):
        det.append(f"Queues > Simple Queues: crear/actualizar {len(servs)} colas con la velocidad de cada plan")
    det.append(f"PPP > Profiles / planes usados: {len(planes)} ({', '.join(planes[:6])}{'…' if len(planes) > 6 else ''})")
    det.append(f"Firewall > Address List 'morosos': {susp} IPs de clientes suspendidos (corte de servicio)")
    sin_ip = sum(1 for x in servs if not (x["ip"] or "").strip())
    if sin_ip:
        det.append(f"Aviso: {sin_ip} servicios no tienen IP asignada")
    return det


@r.post("/red/routers/{rid:int}/reparar")
def router_reparar(request: Request, rid: int, aplicar: int = 0):
    """Julio 19/12: Reparar de verdad. Primero vista previa (lee el router); con aplicar=1 crea perfiles, secrets y morosos que falten."""
    from fastapi.responses import JSONResponse
    from . import provision, crud
    if not fila("SELECT id FROM server WHERE id=:i", i=rid):
        return JSONResponse({"estado": "error", "salida": "Router no encontrado"})
    if not provision.habilitado(rid):
        return JSONResponse({"estado": "simulacion", "detalle": _plan_reparar(rid),
                             "salida": "Este router no tiene alta automática autorizada: solo se muestra lo que se haría."})
    try:
        res, det = provision.reparar_router(rid, bool(aplicar))
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"estado": "error", "salida": f"No se pudo leer el router: {e}"})
    if aplicar:
        crud.log(0, int((request.state.op or {}).get("id") or 0), f"Reparar router {rid}: {res}")
        return JSONResponse({"estado": "ok", "salida": "Aplicado. " + res, "detalle": det[:300]})
    hay = any(x for x in det if not x.startswith("Aviso"))
    return JSONResponse({"estado": "previa", "salida": ("Vista previa (aún no se cambió nada). " if hay else "El router ya está en orden. ") + res,
                         "detalle": det[:300], "aplicar": hay})


@r.post("/red/routers/{rid:int}/proteger")
def router_proteger(rid: int):
    from fastapi.responses import JSONResponse
    sv = fila("SELECT nodo FROM server WHERE id=:i", i=rid)
    if not sv:
        return JSONResponse({"estado": "error", "salida": "Router no encontrado"})
    from . import mikrotik as _mk
    elegida = _mk.wan_guardada(rid)
    wan, puerto_proxy, info = elegida or "", "8080,3128", [f"Router: {sv['nodo']}"]
    try:  # con conexión API se leen la WAN (si no se eligió una) y el puerto real del web-proxy
        api = _mk.conectar(rid)
        try:
            auto = _mk.wan_detectada(api)
            if not wan:
                wan = auto
            px = (api.leer("/ip/proxy/print", "=.proplist=enabled,port") or [{}])[0]
            dns = (api.leer("/ip/dns/print", "=.proplist=allow-remote-requests") or [{}])[0]
            puerto_proxy = px.get("port") or puerto_proxy
            info += [f"Interface WAN: {wan} " + ("(elegida en la pestaña Mikrotik)" if elegida else "(detectada por la ruta por defecto)"),
                     f"Web-proxy: {'activado' if px.get('enabled') == 'true' else 'desactivado'} en el puerto {px.get('port', '?')}",
                     f"DNS caché para equipos remotos: {'permitido' if dns.get('allow-remote-requests') == 'true' else 'no permitido'}"]
            if elegida and auto and auto != elegida:
                info.append(f"Atención: la ruta por defecto sale por {auto}, distinta de la WAN elegida")
        finally:
            api.cerrar()
    except Exception:  # noqa: BLE001
        info.append("Sin conexión API: no se pudo leer el router; se usan los puertos 8080/3128")
    if not wan:
        return JSONResponse({"estado": "error", "salida": "Elige la interface WAN del router en la pestaña Mikrotik antes de usar Proteger"})
    defs = [{"chain": "input", "in-interface": wan, "protocol": "tcp", "dst-port": puerto_proxy, "action": "drop", "comment": "InventaWISP: proteger webproxy"},
            {"chain": "input", "in-interface": wan, "protocol": "udp", "dst-port": "53", "action": "drop", "comment": "InventaWISP: proteger DNS cache"},
            {"chain": "input", "in-interface": wan, "protocol": "tcp", "dst-port": "53", "action": "drop", "comment": "InventaWISP: proteger DNS cache"}]
    reglas = ["/ip firewall filter add " + " ".join(f'{k}="{v}"' if k == "comment" else f"{k}={v}" for k, v in d.items()) for d in defs]
    if not _mk.escritura_autorizada(rid):
        return JSONResponse({"estado": "simulacion", "detalle": info + reglas,
                             "salida": "Modo prueba: estas son las reglas que se instalarían en el MikroTik. No se envió nada al router."})
    try:
        api = _mk.conectar(rid)
        try:
            existentes = api.leer("/ip/firewall/filter/print", "=.proplist=.id,comment,protocol,dst-port,in-interface")
            hechas = []
            for d in defs:
                if any(e.get("comment") == d["comment"] and e.get("protocol") == d["protocol"] and e.get("dst-port") == d["dst-port"]
                       and e.get("in-interface") == d["in-interface"] for e in existentes):
                    hechas.append(f"Ya existía: {d['protocol']}/{d['dst-port']} en {wan}")
                    continue
                api.escribir_regla("add", **d)
                hechas.append(f"Instalada: drop {d['protocol']}/{d['dst-port']} entrando por {wan}")
        finally:
            api.cerrar()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"estado": "error", "detalle": info, "salida": f"No se pudo instalar: {e}"})
    crud.log(0, 0, f"Proteger router {sv['nodo']}: reglas Inventa ISP instaladas en {wan}")
    return JSONResponse({"estado": "ok", "detalle": info + hechas,
                         "salida": "Reglas instaladas en el MikroTik. Para quitarlas: botón 'Quitar protección' o borrar las reglas con comentario 'InventaWISP:'."})


@r.post("/red/routers/{rid:int}/proteger/quitar")
def router_proteger_quitar(rid: int):
    from fastapi.responses import JSONResponse
    from . import mikrotik as _mk
    if not _mk.escritura_autorizada(rid):
        return JSONResponse({"estado": "error", "salida": "Router no autorizado para escritura"})
    api = _mk.conectar(rid)
    try:
        quitadas = 0
        for e in api.leer("/ip/firewall/filter/print", "=.proplist=.id,comment"):
            if str(e.get("comment", "")).startswith("InventaWISP: proteger"):
                api.escribir_regla("remove", id=e[".id"])
                quitadas += 1
    finally:
        api.cerrar()
    return JSONResponse({"estado": "ok", "salida": f"{quitadas} reglas de Inventa ISP quitadas"})


USOS = [("clientes", "Router de clientes (Inventa ISP: PPPoE, corte, InventaOLT)"), ("respaldo", "Solo respaldo (no tiene clientes)")]
CAMPOS_NUEVO = [("Nuevo Router", [Campo("uso", "Uso del router", "select", USOS,
                                        ayuda="«Solo respaldo»: se respalda cada día (.rsc y .backup) y avisa si se cae, pero no se usa para clientes"),
                                  Campo("nodo", "Nombre", requerido=True, placeholder="Nombre del router"),
                                  Campo("ip", "IP Mikrotik", requerido=True, placeholder="Ip o url de conexión"),
                                  Campo("user", "Usuario Mikrotik", placeholder="usuario de conexión"),
                                  Campo("pass", "Contraseña Mikrotik", "clave", placeholder="contraseña de conexión"),
                                  Campo("puerto", "Puerto API (solo respaldo)", "numero", placeholder="8729",
                                        ayuda="Solo para «Solo respaldo»: 8729 = API-SSL, 8728 = API")])]


# ---------------------------------------------------------------- Comandos para habilitar la API (ventana informativa)
API_USUARIO, API_PUERTO = "inventaISP", 8738  # valores que propone la ventana; la contraseña nunca va escrita aquí


@r.get("/red/routers/comandos-api")
def router_comandos(request: Request, router: int = 0, respaldo: int = 0):
    """Comandos para pegar en el MikroTik (Julio 23/12). Solo muestra texto: no se conecta para escribir nada."""
    from . import mikrotik as _mk
    from .radius_mk import _ip_servidor
    x, nombre, secreto = None, "", ""
    if router:
        _mk.preparar()
        nombre = valor("SELECT nodo FROM server WHERE id=:i", i=router) or ""
        x = fila("SELECT usuario, puerto, usar_ssl, clave FROM iw_router_api WHERE server_id=:i", i=router)
        secreto = f"router:{router}"
    elif respaldo:
        _mk.tabla_respaldo()
        x = fila("SELECT nombre, usuario, puerto, usar_ssl, clave FROM iw_routers_respaldo WHERE id=:i", i=respaldo)
        nombre, secreto = (x or {}).get("nombre", ""), f"respaldo:{respaldo}"
    x = x or {}
    return _pagina(request, "router_comandos.html", titulo="Comandos de API" + (f" · {nombre}" if nombre else ""),
                   usuario=x.get("usuario") or API_USUARIO, puerto=x.get("puerto") or API_PUERTO, ssl=bool(x.get("usar_ssl")),
                   secreto=secreto if x.get("clave") else "", ip_servidor=_ip_servidor(request),
                   consulta=f"router={router}&respaldo={respaldo}")


@r.get("/red/routers/comandos-api/ip.json")
def router_comandos_ip(router: int = 0, respaldo: int = 0):
    """IP real del servidor según el propio router; si todavía no conecta, según otro router que sí conecta (solo lectura)."""
    from fastapi.responses import JSONResponse
    from . import mikrotik as _mk
    _mk.preparar()
    prueba = []
    if respaldo:
        _mk.tabla_respaldo()
        x = fila("SELECT nombre, usuario FROM iw_routers_respaldo WHERE id=:i", i=respaldo)
        if x:
            prueba.append((x["nombre"], x["usuario"], lambda: _mk.conectar_respaldo(respaldo)))
    for x in filas("SELECT sv.id, sv.nodo, a.usuario FROM server sv JOIN iw_router_api a ON a.server_id=sv.id "
                   "WHERE a.clave<>'' AND (sv.id=:i OR sv.estado='CONECTADO') ORDER BY sv.id=:i DESC, sv.id LIMIT 3", i=router):
        prueba.append((x["nodo"], x["usuario"], lambda i=x["id"]: _mk.conectar(i)))
    for nombre, usuario, conectar in prueba:
        try:
            api = conectar()
            try:
                ip = _mk.ip_vista(api, usuario)
            finally:
                api.cerrar()
        except Exception:  # noqa: BLE001 - router caído, sin permiso o clave cambiada: se prueba con el siguiente
            continue
        if ip:
            return JSONResponse({"ip": ip, "router": nombre})
    return JSONResponse({"ip": "", "router": ""})


@r.get("/red/routers/nuevo")
def router_nuevo(request: Request, uso: str = "clientes"):
    return _pagina(request, "form.html", titulo="Nuevo Router", grupos=CAMPOS_NUEVO, valores={"uso": uso if uso in ("clientes", "respaldo") else "clientes"},
                   volver="/red/routers")


CAMPOS_RESPALDO = [("Router solo para respaldo", [
    Campo("nombre", "Nombre", requerido=True, placeholder="Ej. CORE_Chiclayo"),
    Campo("ip", "IP del router", requerido=True, placeholder="IP o dominio, sin puerto"),
    Campo("puerto", "Puerto API", "numero", ayuda="API-SSL: 8729 · API: 8728 (o el puerto que redirijas)"),
    Campo("usar_ssl", "Usar API-SSL", "switch"),
    Campo("usuario", "Usuario", requerido=True, ayuda="Con permisos read, write, policy, sensitive, ftp y api"),
    Campo("clave", "Contraseña", "clave", ayuda="Se guarda cifrada. Déjala vacía para no cambiarla"),
    Campo("alertas", "Avisar si se cae", "switch"), Campo("activo", "Activo (se respalda)", "switch"),
    Campo("notas", "Notas")])]


def _datos_respaldo(f) -> dict:
    try:
        puerto = int(f.get("puerto") or 8729)
    except ValueError:
        raise ValueError("Puerto no válido")
    return {"nombre": (f.get("nombre") or f.get("nodo") or "").strip()[:80], "ip": (f.get("ip") or "").split(":")[0].strip()[:120],
            "puerto": puerto, "usar_ssl": 1 if f.get("usar_ssl") or (f.get("uso") == "respaldo" and f.get("usar_ssl") is None and puerto == 8729) else 0,
            "usuario": (f.get("usuario") or f.get("user") or "").strip()[:80], "clave": f.get("clave") or f.get("pass") or "",
            "alertas": 1 if f.get("alertas") or f.get("uso") == "respaldo" else 0, "activo": 1 if f.get("activo") or f.get("uso") == "respaldo" else 0,
            "notas": (f.get("notas") or "").strip()[:255]}


def _probar_respaldo(rid: int) -> str:
    from . import mikrotik as _mk
    try:
        api = _mk.conectar_respaldo(rid)
        try:
            v = (api.leer("/system/resource/print", "=.proplist=version,board-name") or [{}])[0]
            ident = (api.leer("/system/identity/print") or [{}])[0].get("name", "")
        finally:
            api.cerrar()
        with engine.begin() as c:
            c.execute(text("UPDATE iw_routers_respaldo SET version=:v, modelo=:m, estado='CONECTADO' WHERE id=:i"),
                      {"v": v.get("version", ""), "m": v.get("board-name", ""), "i": rid})
        return f"Conectado: {ident} · {v.get('board-name', '')} · RouterOS {v.get('version', '')}"
    except Exception as e:  # noqa: BLE001
        return f"ERROR: {type(e).__name__}: {str(e)[:150]}"


PESTANAS_RESPALDO = [("datos", "fa-solid fa-desktop", "Datos & Configuración"), ("mikrotik", "fa-solid fa-circle-info", "Mikrotik"),
                     ("log", "fa-solid fa-gear", "Log")]


@r.get("/red/routers/respaldo/{rid:int}")
def router_resp_form(request: Request, rid: int, tab: str = "datos"):
    from . import mikrotik as _mk
    _mk.tabla_respaldo()
    v = fila("SELECT * FROM iw_routers_respaldo WHERE id=:i", i=rid)
    if not v:
        return _msg("/red/routers", error="Router no encontrado")
    secretos = {"clave": f"respaldo:{rid}"} if v["clave"] else {}
    v = dict(v, clave="")
    pest = {"pestanas": [(k, f"?tab={k}", Markup('<i class="{}"></i>{}').format(i, n)) for k, i, n in PESTANAS_RESPALDO],
            "pestana": tab if tab in ("mikrotik", "log") else "datos", "pestanas_inv": True}
    if pest["pestana"] != "datos":
        return _pagina(request, "router_respaldo.html", v=v, tab=tab, registros=_log_sistema(v["nombre"], v["ip"]) if tab == "log" else [], **pest)
    return _pagina(request, "form.html", titulo=f"Router de respaldo: {v['nombre']}", grupos=CAMPOS_RESPALDO, valores=v, volver="/red/routers", secretos=secretos, **pest,
                   nota="Se respalda cada día junto con los demás routers (Ajustes › Cloud › Telegram): export con contraseñas (.rsc) y backup sin clave (.backup).")


@r.post("/red/routers/respaldo/{rid:int}")
async def router_resp_guardar(request: Request, rid: int):
    from . import mikrotik as _mk
    f = await request.form()
    try:
        d = _datos_respaldo(f)
        d["usar_ssl"], d["alertas"], d["activo"] = (1 if f.get(k) else 0 for k in ("usar_ssl", "alertas", "activo"))
        _mk.guardar_respaldo(rid, d)
    except ValueError as e:
        return _msg(f"/red/routers/respaldo/{rid}", error=str(e))
    crud.log(0, int(request.state.op["id"]), f"Router de respaldo editado: {d['nombre']}")
    return _msg("/red/routers", ok=f"Router de respaldo guardado · {_probar_respaldo(rid)}")


@r.get("/red/routers/respaldo/{rid:int}/vivo.json")
def router_resp_vivo(rid: int):
    from . import mikrotik as _mk
    return _json_router(lambda: _mk.resumen_respaldo(rid))


@r.get("/red/routers/respaldo/{rid:int}/log.json")
def router_resp_log(rid: int):
    from . import mikrotik as _mk
    return _json_router(lambda: _mk.log_respaldo(rid))


@r.post("/red/routers/respaldo/{rid:int}/probar")
def router_resp_probar(request: Request, rid: int):
    t = _probar_respaldo(rid)
    return _msg("/red/routers", **({"error": t} if t.startswith("ERROR") else {"ok": t}))


@r.post("/red/routers/respaldo/{rid:int}/eliminar")
def router_resp_eliminar(request: Request, rid: int):
    x = fila("SELECT nombre FROM iw_routers_respaldo WHERE id=:i", i=rid)
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_routers_respaldo WHERE id=:i"), {"i": rid})
    crud.log(0, int(request.state.op["id"]), f"Router de respaldo eliminado: {x['nombre'] if x else rid}")
    return _msg("/red/routers", ok="Router de respaldo eliminado")


@r.post("/red/routers/nuevo")
async def router_nuevo_guardar(request: Request):
    f = await request.form()
    if f.get("uso") == "respaldo":
        from . import mikrotik as _mk
        try:
            d = _datos_respaldo(f)
            if not d["nombre"] or not d["ip"] or not d["usuario"] or not d["clave"]:
                raise ValueError("Para un router de respaldo indica nombre, IP, usuario y contraseña")
            rid = _mk.guardar_respaldo(0, d)
        except ValueError as e:
            return _msg("/red/routers/nuevo", error=str(e))
        crud.log(0, int(request.state.op["id"]), f"Router solo de respaldo agregado: {d['nombre']} ({d['ip']})")
        t = _probar_respaldo(rid)
        return _msg("/red/routers", **({"error": f"Router guardado, pero no conecta: {t}"} if t.startswith("ERROR") else {"ok": f"Router de respaldo agregado · {t}"}))
    try:
        d = crud.valores_form([c_ for c_ in _todos(CAMPOS_NUEVO) if c_.nombre not in ("uso", "puerto", "usar_ssl")], f)
        d.update(seguridad="1", seguridad2="0", velocidad="profile", flow="1", port_api="8728", estado="", version="")
        nid = crud.guardar("server", "id", 0, crud.completar("server", d))
    except Exception as e:  # noqa: BLE001
        return _msg("/red/routers/nuevo", error=str(e))
    return _msg(f"/red/routers/{nid}", ok="Router registrado")


def _log_sistema(nombre: str, ip: str) -> list:
    """Últimos registros de Inventa ISP que mencionan un router por su nombre o su IP."""
    return filas("SELECT id, fechalog, log FROM logsistema WHERE id > (SELECT MAX(id) - 150000 FROM logsistema) "
                 "AND (log LIKE :n OR log LIKE :ip) ORDER BY id DESC LIMIT 300",
                 n=f"%{nombre}%", ip=f"%{(ip or '').split(':')[0]}%")


@r.get("/red/routers/{rid:int}")
def router_ver(request: Request, rid: int, tab: str = "datos"):
    v = fila("SELECT * FROM server WHERE id=:i", i=rid)
    if not v:
        return _msg("/red/routers", error="Router no encontrado")
    d = {}
    if tab == "bloqueo":
        d["reglas"] = filas("SELECT id, ip, valor, estado, tipo FROM firewall WHERE nodo=:i ORDER BY id DESC", i=rid)
    elif tab == "log":
        d["log"] = _log_sistema(v["nodo"], v["ip"])
    ipv = valor("SELECT valor FROM iw_ajustes WHERE clave=:k", k=f"router_{rid}_ipvisitadas") if tab == "datos" else ""
    from . import mikrotik as _mk
    _mk.preparar()
    api = fila("SELECT usuario, puerto, usar_ssl ssl_, wan FROM iw_router_api WHERE server_id=:i", i=rid)
    from . import provision as _pv
    return _pagina(request, "router.html", v=v, tab=tab, d=d, api=api, ipvisitadas=ipv == "on", aprovisionar=_pv.habilitado(rid), corte=_pv.corte_habilitado(rid), es_admin=__import__("inventawisp.acceso", fromlist=["x"]).es_libre(request.state.op) or int(request.state.op["id"]) == 1, SEGURIDAD=SEGURIDAD,
                   SEGURIDAD2=SEGURIDAD2, VELOCIDAD=VELOCIDAD, FLOW=FLOW)


@r.post("/red/routers/{rid:int}")
async def router_guardar(request: Request, rid: int):
    form = await request.form()
    campos = [Campo("nodo", "Nombre Router", requerido=True), Campo("coordenadas", "Ubicación"),
              Campo("ip", "IP / Host", requerido=True), Campo("seguridad", "Seguridad"), Campo("seguridad2", "Seguridad alterna"),
              Campo("secret_radius", "Radius Secret"), Campo("ip_radius", "Radius NAS IP"),
              Campo("flow", "Registro de tráfico"), Campo("velocidad", "Control Velocidad")]
    try:
        crud.guardar("server", "id", rid, crud.valores_form(campos, form))
        # Credenciales API: propias de Inventa ISP (cifradas); las de MikroWISP (server.user/pass) no se tocan
        usuario = (form.get("api_usuario") or "").strip()
        if usuario:
            from . import mikrotik as _mk
            ipp = (form.get("ip") or "").split(":")
            prev = fila("SELECT puerto, usar_ssl FROM iw_router_api WHERE server_id=:i", i=rid) if _mk.preparar() is None else None
            puerto = int(prev["puerto"]) if prev else (int(ipp[1]) if len(ipp) > 1 and ipp[1].isdigit() else 8728)
            _mk.guardar_credenciales(rid, usuario, form.get("pass") or None, puerto, bool(prev and prev["usar_ssl"]))
        from sqlalchemy import text as _t
        from .db import engine as _e
        with _e.begin() as c:
            c.execute(_t("REPLACE INTO iw_ajustes (clave, valor) VALUES (:k, :v)"),
                      {"k": f"router_{rid}_ipvisitadas", "v": "on" if form.get("ipvisitadas") else ""})
            # alta automática de PPPoE (lista de routers en 'aprovisionar_routers')
            lst = [x.strip() for x in (c.execute(_t("SELECT valor FROM iw_ajustes WHERE clave='aprovisionar_routers'")).scalar() or "").split(",") if x.strip()]
            from . import acceso as _ac
            if _ac.es_libre(request.state.op) or int(request.state.op["id"]) == 1:  # solo el administrador cambia la alta automática
                lst = [x for x in lst if x != str(rid)] + ([str(rid)] if form.get("aprovisionar") else [])
            c.execute(_t("REPLACE INTO iw_ajustes (clave, valor) VALUES ('aprovisionar_routers', :v)"), {"v": ",".join(lst)})
            # corte y reconexión de TODOS los clientes en este router (lista morosos, como MikroWISP): solo el administrador
            lc = [x.strip() for x in (c.execute(_t("SELECT valor FROM iw_ajustes WHERE clave='corte_routers'")).scalar() or "").split(",") if x.strip()]
            if _ac.es_libre(request.state.op) or int(request.state.op["id"]) == 1:
                antes_c = str(rid) in lc
                lc = [x for x in lc if x != str(rid)] + ([str(rid)] if form.get("corte") else [])
                if antes_c != bool(form.get("corte")):
                    crud.log(0, int(request.state.op["id"]), f"Router #{rid}: corte y reconexión en el MikroTik {'AUTORIZADO' if form.get('corte') else 'desactivado (solo simulación)'}")
            c.execute(_t("REPLACE INTO iw_ajustes (clave, valor) VALUES ('corte_routers', :v)"), {"v": ",".join(lc)})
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
        pct1 = round(uso * 100 / total, 1)
        color = "#00acac" if pct1 < 70 else ("#f59c1a" if pct1 < 90 else "#ff5b57")
        x["uso"] = (f'<div class="barra-uso"><div style="width:{min(pct1, 100)}%;background:{color}"></div>'
                    f'<span>{pct1}% ({uso} de {total})</span></div>')
        x["tipo_txt"] = "ESTATICO" if int(x["tipo"] or 0) == 0 else "POOL"
        x["tipo_txt_color"] = "#00acac"
    return _pagina(request, "lista.html", titulo="Redes IPv4", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("nombre", "Nombre", "link"), ("red", "Red", ""), ("uso", "Uso IPs", "html"),
                             ("cidr", "CIDR", ""), ("router", "Router", ""), ("tipo_txt", "Tipo", "lbl")],
                   url_nuevo="/red/ipv4/nuevo", url_editar="/red/ipv4/{id}", url_eliminar="/red/ipv4/{id}/eliminar",
                   acciones=[{"url": "/red/ipv4/{id}/detalle", "titulo": "Detalles de Red", "icono": "fa-solid fa-circle-info", "modal": "lg"},
                             {"url": "/red/ipv4/{id}/escanear", "titulo": "Escanear red", "icono": "fa-solid fa-sitemap"}])


def _campos_red():
    return [("", [
        Campo("nombre", "Nombre", requerido=True, placeholder="nombre de red"),
        Campo("nodo", "Router", "select", [("", "Seleccionar...")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")],
              requerido=True),
        Campo("red", "Red", requerido=True, placeholder="Ejm: 192.168.1.0", prefijo="fa-solid fa-sitemap", ayuda="Ejm: 192.168.1.0"),
        Campo("cidr", "CIDR", "select", [(str(i), f"{i} ({ipaddress.ip_network(f'0.0.0.0/{i}').netmask} - "
                                                f"{2 ** (32 - i) - 2:,} hosts, {2 ** (32 - i):,} IP)") for i in range(8, 31)]),
        Campo("tipo", "Tipo de Uso", "select", [("", "Seleccionar..."), ("0", "Estático"), ("1", "Pool")], requerido=True),
    ])]


@r.get("/red/ipv4/{nid:int}")
@r.get("/red/ipv4/nuevo")
def red_form(request: Request, nid: int = 0):
    v = fila("SELECT * FROM ipv4 WHERE id=:i", i=nid) if nid else {"cidr": "24"}
    return _pagina(request, "form.html", titulo="Editar Red IPv4" if nid else "Nueva Red IPv4", grupos=_campos_red(),
                   valores=v, volver="/red/ipv4")


@r.post("/red/ipv4/{nid:int}")
@r.post("/red/ipv4/nuevo")
async def red_guardar(request: Request, nid: int = 0):
    try:
        datos = crud.valores_form(_todos(_campos_red()), await request.form())
        if not datos.get("nodo") or datos.get("tipo") in (None, ""):
            raise ValueError("Selecciona el router y el tipo de uso")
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


def _uso_red(n):
    uso = {}
    for sv in filas("SELECT s.ip, s.pppuser, u.id uid, u.nombre, u.estado FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.ip<>''"):
        for p in str(sv["ip"]).replace(" ", "").split(","):
            try:
                ip = ipaddress.ip_address(p.split("/")[0])
            except ValueError:
                continue
            if ip in n:
                uso[ip] = sv
    return uso


@r.get("/red/ipv4/{nid:int}/detalle")
def red_detalle(request: Request, nid: int):
    """Detalles de Red (ventana): calculadora de la red, como MikroWISP."""
    x = fila("SELECT * FROM ipv4 WHERE id=:i", i=nid)
    n = _red(x) if x else None
    if not n:
        return _msg("/red/ipv4", error="Red no válida")
    fil = [(e, str(ip), f"{int(ip):08X}", f"{int(ip):032b}") for e, ip in
           (("Dirección IP:", n.network_address), ("Máscara de subred:", n.netmask), ("Network Portion:", n.network_address),
            ("Host Portion:", ipaddress.ip_address(0)))]
    fil += [(e, v, "", "") for e, v in (("Número de direcciones IP:", f"{n.num_addresses:,}"),
                                         ("Número de IP utilizables:", f"{max(n.num_addresses - 2, 0):,}"),
                                         ("Rango de direcciones IP:", f"{n.network_address} - {n.broadcast_address}"),
                                         ("Broadcast :", str(n.broadcast_address)))]
    return _pagina(request, "ipv4_detalle.html", titulo=f"Detalles Red IPv4 {n}", red=n, filas_calc=fil, x=x,
                   ocupadas=len(_uso_red(n)), utiles=max(n.num_addresses - 2, 0))


@r.get("/red/ipv4/{nid:int}/escanear")
def red_escanear(request: Request, nid: int, subred: str = ""):
    """Escanear Red: IPs de la red con quién la usa y ping en vivo, como MikroWISP."""
    x = fila("SELECT * FROM ipv4 WHERE id=:i", i=nid)
    n = _red(x) if x else None
    if not n:
        return _msg("/red/ipv4", error="Red no válida")
    subredes = list(n.subnets(new_prefix=24)) if n.prefixlen < 24 else [n]
    sel = next((s_ for s_ in subredes if str(s_.network_address) == subred), None)
    uso = _uso_red(n)
    tipo = "Pool" if int(x["tipo"] or 0) == 1 else "Estático"
    ips = [ip for ip in n.hosts() if not sel or ip in sel][:4096]
    lista = [{"ip": str(ip), "tipo": tipo if ip in uso else "- - -", "por": uso[ip]["nombre"] if ip in uso else "- - -",
              "uid": uso[ip]["uid"] if ip in uso else 0} for ip in ips]
    return _pagina(request, "ipv4_escanear.html", titulo="Escanear Red", red=n, x=x, lista=lista, subredes=subredes,
                   sel=str(sel.network_address) if sel else "")


@r.post("/red/ipv4/ping")
async def red_ping(request: Request):
    """Ping (1 paquete, 1 s) a las IPs visibles en Escanear Red. Solo direcciones privadas, máx. 100 por llamada."""
    import asyncio
    datos = await request.json()
    ips = []
    for t in (datos.get("ips") or [])[:100]:
        try:
            ip = ipaddress.ip_address(str(t))
        except ValueError:
            continue
        if ip.is_private:
            ips.append(str(ip))

    async def uno(ip):
        try:
            p = await asyncio.create_subprocess_exec("ping", "-c", "1", "-W", "1", "-n", ip,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out = (await p.communicate())[0].decode(errors="ignore")
            import re as _re
            m = _re.search(r"time[=<]([\d.]+)", out)
            return ip, float(m.group(1)) if p.returncode == 0 and m else None
        except FileNotFoundError:
            return ip, None
    from fastapi.responses import JSONResponse
    return JSONResponse(dict(await asyncio.gather(*(uno(i) for i in ips))))


# ---------------------------------------------------------------- Monitoreo y Cajas NAP
CAMPOS_EMISOR = [("", [
    Campo("nombre", "Nombre Emisor", requerido=True, placeholder="Emisor principal"), Campo("ip", "Dirección IP", requerido=True, placeholder="192.168.1.20"),
    Campo("fabricante", "Fabricante / Tipo", "select", [("0", "MikroTik"), ("1", "Ubiquiti M"), ("2", "Ubiquiti AC"), ("3", "Cambium"),
                                                        ("4", "TP-Link"), ("5", "Mimosa"), ("6", "Otro")]),
    Campo("equipo", "Modelo/Nombre", placeholder="RB 1100Ahx2"), Campo("user", "Usuario", placeholder="admin"), Campo("password", "Contraseña", "clave"),
    Campo("snmp", "monitoreo SNMP", "switch"),
    Campo("snmp_comunidad", "Comunidad SNMP", placeholder="public"), Campo("snmp_version", "Versión SNMP", "select", [("1", "Versión 1"), ("2", "Versión 2")]),
])]
CAMPOS_NAP = [("", [
    Campo("descripcion", "Nombre", requerido=True, placeholder="Caja N1"), Campo("coordenadas", "Coordenadas", placeholder="Lg,Lt", requerido=True),
    Campo("ubicacion", "Ubicacion", placeholder="Av xxx 123", requerido=True), Campo("puertos", "Puertos", "numero", placeholder="16", requerido=True),
    Campo("detalles", "Detalles", "area", placeholder="Poste 5"),
])]


@r.get("/red/monitoreo")
def emisores(request: Request):
    lista = filas("SELECT e.id, e.nombre, e.equipo, e.ip, e.estado, 0 online, 0 activos, 0 suspendidos FROM emisores e ORDER BY e.id")
    for x in lista:
        x["estado"] = "ONLINE" if int(x["estado"] or 0) == 1 else "OFFLINE"
        x["estado_color"] = "#00acac" if x["estado"] == "ONLINE" else "#ff5b57"
    return _pagina(request, "lista.html", titulo="Monitoreo", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("nombre", "Nombre", "link"), ("equipo", "Equipo", ""), ("ip", "IP", ""),
                             ("estado", "Estado", "lbl"), ("online", "Online", "num"), ("activos", "Activos", "num"), ("suspendidos", "Suspendidos", "num")],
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


for _ruta, _tabla, _campos, _tit in [("monitoreo", "emisores", CAMPOS_EMISOR, ("Nuevo Equipo", "Editar Equipo")),
                                     ("nap", "nap", CAMPOS_NAP, ("Nueva Caja NAP", "Editar Caja NAP"))]:
    def _hacer(ruta=_ruta, tabla=_tabla, campos=_campos, tit=_tit):
        @r.get(f"/red/{ruta}/{{iid:int}}")
        @r.get(f"/red/{ruta}/nuevo")
        def _form(request: Request, iid: int = 0):
            v = fila(f"SELECT * FROM {tabla} WHERE id=:i", i=iid) if iid else {}
            return _pagina(request, "form.html", titulo=tit[1] if iid else tit[0], grupos=campos,
                           valores=v, volver=f"/red/{ruta}",
                           secretos={"password": f"emisor:{iid}:password"} if tabla == "emisores" and (v or {}).get("password") else {})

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
def trafico(request: Request, pop: int = 0, zona: int = 0, plan: int = 0, tab: str = "resumen", ano: int = 0):
    pest = [("resumen", "/red/trafico", "LISTA TRAFICO"), ("mensual", "/red/trafico?tab=mensual", "GRAFICOS")]
    cond, p = [], {}
    if pop:
        cond.append("s.nodo=:pop"); p["pop"] = pop
    if zona:
        cond.append("a.zona=:zona"); p["zona"] = zona
    if plan:
        cond.append("s.idperfil=:plan"); p["plan"] = plan
    w = (" AND " + " AND ".join(cond)) if cond else ""
    sel = lambda nombre, ops, v: (f'<label>{nombre} <select class="f" name="{nombre.lower()}"><option value="0">Cualquiera</option>' +
                                  "".join(f'<option value="{i}" {"selected" if i == v else ""}>{t}</option>' for i, t in ops) + "</select></label>")
    pops = [(x["id"], x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    zonas = [(x["id"], x["zona"]) for x in filas("SELECT id, zona FROM zonas ORDER BY zona")]
    planes = [(x["id"], x["plan"]) for x in filas("SELECT id, plan FROM perfiles ORDER BY plan")]
    filtros = (f'<input type="hidden" name="tab" value="{tab}">' + sel("Router", pops, pop).replace('name="router"', 'name="pop"') +
               sel("Zona", zonas, zona) + sel("Plan", planes, plan))
    if tab == "mensual":
        anos = [x["a"] for x in filas("SELECT DISTINCT YEAR(acctstarttime) a FROM radacct ORDER BY a DESC")] or [2023]
        ano = ano or anos[0]
        filtros += '<label>Año <select class="f" name="ano">' + "".join(f'<option {"selected" if x == ano else ""}>{x}</option>' for x in anos) + "</select></label>"
        # radacct (utf8mb4) y tblservicios (latin1) no comparten índice: se filtra por la lista de usuarios PPP
        extra, pu = "", {}
        if cond:
            users = tuple(x["pppuser"] for x in filas(f"SELECT s.pppuser FROM tblservicios s LEFT JOIN tblavisouser a ON a.cliente=s.idcliente "
                                                       f"WHERE 1=1 {w}", **p) if x["pppuser"]) or ("-",)
            extra, pu = "AND r.username IN :u", {"u": users}
        lista = filas(f"SELECT MONTH(r.acctstarttime) mes, COUNT(*) sesiones, ROUND(SUM(r.acctoutputoctets)/1073741824,2) bajada, "
                      f"ROUND(SUM(r.acctinputoctets)/1073741824,2) subida, COUNT(DISTINCT r.username) clientes FROM radacct r "
                      f"WHERE r.acctstarttime >= :d0 AND r.acctstarttime < :d1 {extra} GROUP BY mes ORDER BY mes",
                      d0=f"{ano}-01-01", d1=f"{ano + 1}-01-01", **pu)
        meses = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
        for x in lista:
            x["mes"] = meses[int(x["mes"])]
        mx = max([float(x["bajada"] or 0) for x in lista] + [1])
        barras = "".join(
            f'<g><rect x="{40 + i * 62}" y="{200 - float(x["bajada"] or 0) / mx * 170:.0f}" width="22" height="{float(x["bajada"] or 0) / mx * 170:.0f}" fill="#2f6fd6"><title>Descarga {x["bajada"]} GB</title></rect>'
            f'<rect x="{64 + i * 62}" y="{200 - float(x["subida"] or 0) / mx * 170:.0f}" width="22" height="{float(x["subida"] or 0) / mx * 170:.0f}" fill="#43a047"><title>Subida {x["subida"]} GB</title></rect>'
            f'<text x="{63 + i * 62}" y="216" font-size="10" text-anchor="middle" fill="#555">{x["mes"][:3]}</text></g>' for i, x in enumerate(lista))
        grafico = (f'<div style="margin:6px 0 14px"><svg viewBox="0 0 {max(80 + len(lista) * 62, 400)} 225" style="width:100%;max-width:900px;height:240px">'
                   f'<line x1="34" y1="200" x2="{60 + len(lista) * 62}" y2="200" stroke="#ccc"/>{barras}'
                   f'<text x="34" y="20" font-size="10" fill="#555">GB (máx {mx:,.0f})</text></svg>'
                   '<span style="font-size:11px"><b style="color:#2f6fd6">■</b> Descarga <b style="color:#43a047">■</b> Subida</span></div>')
        return _pagina(request, "lista.html", titulo="Gráficos de tráfico", pk="mes", filas=lista, filtros=filtros, pestanas=pest, pestana="mensual",
                       nota=grafico,
                       columnas=[("mes", "Mes", ""), ("clientes", "Clientes", "num"), ("sesiones", "Sesiones", "num"),
                                 ("bajada", "Descarga GB", "num"), ("subida", "Subida GB", "num")])
    servs = {x["pppuser"]: x for x in filas(
        f"SELECT s.pppuser, u.id uid, u.nombre, sv.nodo router FROM tblservicios s LEFT JOIN usuarios u ON u.id=s.idcliente "
        f"LEFT JOIN server sv ON sv.id=s.nodo LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE s.pppuser<>'' {w}", **p)}
    lista = []
    for r_ in filas("SELECT radacctid n, username, framedipaddress ip, acctstarttime inicio, SEC_TO_TIME(acctsessiontime) tiempo, "
                    "ROUND(acctoutputoctets/1048576) bajada, ROUND(acctinputoctets/1048576) subida, callingstationid mac "
                    "FROM radacct ORDER BY radacctid DESC LIMIT 5000"):
        sv = servs.get(r_["username"])
        if cond and not sv:
            continue
        r_.update(uid=sv["uid"] if sv else None, nombre=sv["nombre"] if sv else "", router=sv["router"] if sv else "")
        lista.append(r_)
        if len(lista) >= 200:
            break
    for x in lista:
        x["cliente"] = f'<a href="/clientes/{x["uid"]}">{x["nombre"]}</a>' if x["uid"] else ""
    return _pagina(request, "lista.html", titulo="Tráfico", pk="n", filas=lista, filtros=filtros, pestanas=pest, pestana="resumen",
                   columnas=[("n", "#", ""), ("cliente", "Cliente", "html"), ("ip", "IP", ""), ("bajada", "Descarga MB", "num"),
                             ("subida", "Subida MB", "num"), ("username", "User PPP/HS", ""), ("inicio", "Fecha", ""),
                             ("tiempo", "Tiempo", ""), ("mac", "MAC", ""), ("router", "Router", "")],
                   nota="Sesiones guardadas en radacct (MikroWISP dejó de registrarlas en nov-2023). El tráfico en vivo llegará con la "
                        "conexión a los MikroTik o con la migración a RADIUS.")




# ---------------------------------------------------------------- Conexión API (solo lectura)
@r.post("/red/routers/{rid:int}/api")
async def router_api_guardar(request: Request, rid: int):
    from . import mikrotik as _mk
    f = await request.form()
    usuario = (f.get("api_usuario") or "").strip()
    if not usuario:
        return _msg(f"/red/routers/{rid}?tab=mikrotik", error="Indica el usuario API")
    try:
        puerto = int(f.get("api_puerto") or 8728)
    except ValueError:
        return _msg(f"/red/routers/{rid}?tab=mikrotik", error="Puerto no válido")
    _mk.guardar_credenciales(rid, usuario, f.get("api_clave") or None, puerto, bool(f.get("api_ssl")), f.get("wan", ""))
    return _msg(f"/red/routers/{rid}?tab=mikrotik", ok="Conexión API guardada")


def _json_router(leer):
    """Respuesta JSON de una lectura en vivo del MikroTik, con el error explicado si no conecta."""
    from fastapi.responses import JSONResponse
    try:
        return JSONResponse({"ok": True, "datos": leer()})
    except LookupError as e:
        return JSONResponse({"ok": False, "error": str(e)})
    except PermissionError as e:
        return JSONResponse({"ok": False, "error": f"Acceso denegado: {e}"})
    except (OSError, ConnectionError, RuntimeError) as e:
        return JSONResponse({"ok": False, "error": f"No se pudo conectar: {type(e).__name__}: {str(e)[:120]}"})


@r.get("/red/routers/{rid:int}/vivo.json")
def router_vivo(rid: int):
    from . import mikrotik as _mk
    return _json_router(lambda: _mk.resumen(rid))
