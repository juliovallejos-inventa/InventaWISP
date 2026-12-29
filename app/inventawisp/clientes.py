"""Clientes: alta (mismo asistente de 3 pasos que MikroWISP), edición, servicios, cambios de
estado, log, Instalaciones, Mapa, Anuncios, Contratos y Correos.

Suspender / activar / retirar cambian el estado en la base y quedan en el log; NO se envía
nada a los MikroTik todavía (se activa con la conexión a la red).
"""
import html
from datetime import date, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()

ESTRATO = [(str(i), t) for i, t in enumerate(["", "1 - Bajo-bajo", "2 - Bajo", "3 - Medio-bajo", "4 - Medio",
                                              "5 - Medio-Alto", "6 - Alto"]) if i]
# Mismos valores que MikroWISP (3 = Correo + SMS, 4 = Telegram, 5 = Correo + Telegram)
AVISOS = [("0", "Desactivado"), ("1", "Correo"), ("2", "SMS"), ("4", "Telegram"), ("5", "Correo + Telegram"),
          ("3", "Correo + SMS"), ("6", "Telegram + SMS")]
DIAS_ANTES = [("0", "Desactivado")] + [(str(i), f"{i} Día{'s' if i > 1 else ''} antes") for i in range(1, 26)]
# Recordatorios: MikroWISP guarda -N para "N días antes" y N para "N días después"
RECORDATORIO = ([("0", "Desactivado")] + [(f"-{i}", f"{i} Día{'s' if i > 1 else ''} Antes") for i in range(1, 11)] +
                [(str(i), f"{i} Día{'s' if i > 1 else ''} después") for i in range(1, 26)])
GRACIA = [(str(i), f"{i} Día{'s' if i != 1 else ''}") for i in range(0, 26)]
MESES_CORTE = [("0", "Desactivado")] + [(str(i), f"{i} Mes{'es' if i > 1 else ''} vencido{'s' if i > 1 else ''}") for i in range(1, 13)]
IMPUESTO = [("NO", "Impuestos incluido"), ("SI", "Mas Impuestos"), ("NADA", "Ninguno")]
ANTENAS = [("0", "Otro"), ("1", "Ubiquiti® M"), ("2", "Ubiquiti® AC"), ("3", "Mikrotik"), ("4", "Cambium Networks (ePMP)")]
TIPO_IPV4 = [("0", "IP fija (Estática)"), ("1", "IP dinámica (Pool IPs)"), ("2", "Ninguno (router asignará IP)")]


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    q = (sep + "ok=" + quote(ok)) if ok else ((sep + "error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


def _op(request):
    return int(request.state.op["id"])


def _zonas():
    return [("0", "")] + [(str(x["id"]), x["zona"]) for x in filas("SELECT id, zona FROM zonas ORDER BY zona")]


def _campos_datos(nuevo=False):
    c = [Campo("nombre", "Nombre Completo", requerido=True), Campo("cedula", "Nº Identificación",
                                                                   ayuda="DNI, RUC, CE…"),
         Campo("direccion_principal", "Dirección principal"), Campo("telefono", "Teléfono fijo"),
         Campo("movil", "Teléfono Movil"), Campo("correo", "E-mail"),
         Campo("Vendedor", "Vendedor"), Campo("Telefonos", "Telefonos"), Campo("origen", "origen")]
    return c


def _campos_cobro():
    return [Campo("zona", "Ubicación", "select", _zonas()), Campo("tipo_estrato", "Tipo estrato", "select", ESTRATO),
            Campo("tipopago", "Tipo", "select", [("0", "Prepago (Adelantado)"), ("1", "Postpago (Vencido)")]),
            Campo("diapago", "Día pago", "select", [(str(i), f"{i:02d}") for i in range(1, 29)]),
            Campo("diafactura", "Crear Factura", "select", DIAS_ANTES),
            Campo("impuesto", "Tipo impuesto", "select", IMPUESTO),
            Campo("corteautomatico", "Días de gracia", "select", GRACIA),
            Campo("meses", "Aplicar Corte", "select", MESES_CORTE),
            Campo("mora", "Aplicar Mora", "check"), Campo("reconexion", "Aplicar Reconexión", "check"),
            Campo("invoice_electronic", "Emitir Factura/Boleta", "select", [("1", "Activado"), ("0", "Desactivado")]),
            Campo("tipoaviso", "Aviso nueva factura", "select", AVISOS),
            Campo("tiporecordatorio", "Recordatorios de pago", "select", AVISOS),
            Campo("avisosms", "Recordatorio #1", "select", RECORDATORIO),
            Campo("avisosms2", "Recordatorio #2", "select", RECORDATORIO),
            Campo("avisosms3", "Recordatorio #3", "select", RECORDATORIO)]


def _campos_servicio():
    pops = [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    planes = [(str(x["id"]), f"{x['plan']} (S/. {x['costo']})") for x in filas("SELECT id, plan, costo FROM perfiles ORDER BY plan")]
    naps = [("0", "Ninguno")] + [(str(x["id"]), x["descripcion"]) for x in filas("SELECT id, descripcion FROM nap ORDER BY id")]
    return [Campo("nodo", "Router", "select", pops), Campo("idperfil", "Perfil Internet", "select", planes),
            Campo("descripcion", "Descripción", ayuda="Texto que sale en la factura; vacío = nombre del plan"),
            Campo("costo", "Costo", "numero", ayuda="Vacío = precio del plan"),
            Campo("tipoipv4", "Tipo IPv4", "select", [("1", "IP dinámica (Pool IPs)"), ("0", "IP fija (Estática)"),
                                                      ("2", "Ninguno (router asignará IP)")]),
            Campo("ip", "IPv4"), Campo("mac", "Mac"),
            Campo("pppuser", "User PPP/HS", requerido=True), Campo("ppppass", "password PPP/HS"),
            Campo("idnap", "Caja Nap", "select", naps), Campo("portnap", "Puerto Nap", "numero"),
            Campo("direccion", "Dirección"), Campo("coordenadas", "Coordenadas", ayuda="Latitud,Longitud"),
            Campo("instalado", "Fecha Instalación", "fecha"), Campo("onu_sn", "Serie ONU"),
            Campo("firewall_state", "Excluir Firewall", "switch"), Campo("redipv4", "Redes IPv4", "numero"),
            Campo("ipv6_duid", "IPv6 DUID"), Campo("ipv6", "IPv6"), Campo("ppp_localaddress", "Local Address"),
            Campo("ppp_routes", "Routes"), Campo("emisor", "Conectado A", "numero"), Campo("ipap", "IP administración"),
            Campo("antena", "Tipo antena", "numero"), Campo("snmp_comunidad", "Comunidad SNMP"),
            Campo("user_ubnt", "Usuario antena"), Campo("pass_ubnt", "Contraseña antena")]


# ---------------------------------------------------------------- alta de cliente
import ipaddress as _ip  # noqa: E402
import random as _rnd  # noqa: E402
import string as _str  # noqa: E402

from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from . import docid as _docid, phpser as _phpser  # noqa: E402


def _siguiente_id() -> int:
    return int(valor("SELECT AUTO_INCREMENT FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='usuarios'") or
               (valor("SELECT MAX(id) FROM usuarios") or 0) + 1)


def _azar(n, chars=_str.ascii_lowercase + _str.digits):
    return "".join(_rnd.SystemRandom().choice(chars) for _ in range(n))


def _usadas() -> set:
    us = set()
    for x in filas("SELECT ip FROM tblservicios WHERE ip<>''"):
        us.update(i.strip() for i in (x["ip"] or "").split(",") if i.strip())
    return us


def _hosts(pool):
    """IPs asignables de un pool de MikroWISP: sin red, sin broadcast y sin la primera (puerta de enlace)."""
    try:
        red = _ip.ip_network(f"{pool['red']}/{pool['cidr']}", strict=False)
    except ValueError:
        return []
    hs = list(red.hosts())
    hs = hs[1:] if len(hs) > 2 else hs
    # como MikroWISP: tampoco ofrece las .0 ni .255 de cada bloque /24
    return [str(h) for h in hs if not str(h).endswith((".0", ".255"))]


@r.get("/clientes/nuevo/redes.json")
def nuevo_redes(nodo: int = 0):
    usadas = _usadas()
    grupos = []
    for p in filas("SELECT id, nombre, red, cidr, rangos FROM ipv4 WHERE nodo=:n ORDER BY id", n=nodo):
        hs = _hosts(p)
        subs = {}
        for h in hs:
            subs.setdefault(".".join(h.split(".")[:3]) + ".0", []).append(h)
        grupos.append({"titulo": f"{p['red']}/{p['cidr']}", "redes": [
            {"valor": f"{p['id']}|{k}", "texto": f"{k} ({sum(1 for h in v if h not in usadas)} Ips disponibles) - {p['nombre']}"}
            for k, v in subs.items()]})
    return JSONResponse(grupos)


@r.get("/clientes/nuevo/ips.json")
def nuevo_ips(red: str = ""):
    try:
        pid, sub = red.split("|")
        p = fila("SELECT id, red, cidr FROM ipv4 WHERE id=:i", i=int(pid))
    except (ValueError, TypeError):
        return JSONResponse([])
    if not p:
        return JSONResponse([])
    usadas, pref = _usadas(), ".".join(sub.split(".")[:3]) + "."
    return JSONResponse([h for h in _hosts(p) if h.startswith(pref) and h not in usadas])


@r.post("/doc/consultar")
async def doc_consultar(request: Request):
    """Lupa dentro de los campos DNI / RUC de los formularios (data-doc en base.js): solo devuelve nombre y dirección."""
    form = await request.form()
    return JSONResponse(await run_in_threadpool(_docid.consultar, str(form.get("codigo") or "").strip()))


@r.post("/clientes/validar-doc")
async def validar_doc(request: Request):
    form = await request.form()
    codigo = (form.get("codigo") or "").strip()
    res = _docid.consultar(codigo)
    propio = form.get("cliente") or "0"  # desde la ficha: el mismo cliente no cuenta como repetido
    from . import ficha_unica
    ya = ficha_unica.principal(codigo, int(propio) if propio.isdigit() else 0)
    if ya:
        res["existe"] = {"id": int(ya["id"]), "nombre": ya["nombre"], "estado": ya["estado"]}
    return JSONResponse(res)


@r.get("/clientes/nuevo")
def nuevo(request: Request, desde_instalacion: int = 0):
    if desde_instalacion:  # ese documento ya tiene ficha: se trabaja sobre ella, nunca se crea otra (Julio 22/12)
        from . import ficha_unica
        i_ = fila("SELECT cedula, estate FROM instalaciones WHERE id=:i", i=desde_instalacion) or {}
        if i_.get("estate") == "PENDIENTE" and ficha_unica.principal(i_.get("cedula")):
            return RedirectResponse(f"/instalaciones/{desde_instalacion}/aceptar", status_code=303)
    sig = _siguiente_id()
    v = {"tipopago": "0", "diapago": "1", "diafactura": "5", "impuesto": "NO", "corteautomatico": "5", "meses": "1",
         "mora": "", "reconexion": "", "invoice_electronic": "1", "tipoaviso": "0", "avisopantalla": "0", "tiporecordatorio": "1",
         "avisosms": "-2", "avisosms2": "0", "avisosms3": "0", "tipo_estrato": "1", "tipoipv4": "0", "antena": "0",
         "instalado": date.today().isoformat(), "pppuser": f"{sig:010d}", "ppppass": _azar(16, _str.ascii_letters + _str.digits),
         "imp1": "", "imp2": "", "imp3": ""}
    if desde_instalacion:
        i = fila("SELECT * FROM instalaciones WHERE id=:i", i=desde_instalacion) or {}
        v.update(nombre=i.get("cliente", ""), cedula=i.get("cedula", ""), direccion_principal=i.get("direccion", ""),
                 telefono=i.get("telefono", ""), movil=i.get("movil", ""), correo=i.get("email", ""),
                 Vendedor=i.get("Vendedor", ""), Telefonos=i.get("Telefonos", ""), origen=i.get("origen", ""),
                 zona=str(i.get("zona", "")), direccion=i.get("direccion", ""), tipo_estrato=str(i.get("tipo_estrato", "1")))
        # venta de ERP › Ventas: usuario PPPoE DNI@ftth con clave DNI, plan y coordenadas que trajo el vendedor
        from . import ventas_campo
        vta = ventas_campo.de_instalacion(desde_instalacion)
        if vta:
            ced = "".join(ch for ch in str(i.get("cedula") or "") if ch.isalnum())
            if ced:
                v.update(pppuser=f"{ced}@ftth", ppppass=ced)
            v.update(idperfil=str(vta.get("perfil_id") or ""), coordenadas=vta.get("coordenadas") or "")
    ctx = dict(
        v=v, sig=sig, desde_instalacion=desde_instalacion,
        zonas=filas("SELECT id, zona FROM zonas ORDER BY id"), plantillas=filas("SELECT id, nombre FROM predeterminado ORDER BY id"),
        routers=filas("SELECT id, nodo FROM server ORDER BY id"),
        perfiles=filas("SELECT id, plan, costo FROM perfiles WHERE is_disabled=0 ORDER BY plan"),
        naps=filas("SELECT id, descripcion, puertos FROM nap ORDER BY id"), emisores=filas("SELECT id, nombre, ip FROM emisores ORDER BY nombre"),
        o=dict(estrato=ESTRATO, avisos=AVISOS, dias=DIAS_ANTES, rec=RECORDATORIO, gracia=GRACIA, meses=MESES_CORTE,
               impuesto=IMPUESTO, antenas=ANTENAS, tipoipv4=TIPO_IPV4))
    return _pagina(request, "cliente_nuevo.html", **ctx)


@r.post("/clientes/nuevo")
async def nuevo_guardar(request: Request, desde_instalacion: int = 0):
    f = await request.form()
    g = lambda k, d="": (f.get(k) if f.get(k) is not None else d).strip()  # noqa: E731
    try:
        nombre = g("nombre")
        if not nombre:
            raise ValueError("El Nombre Completo es obligatorio")
        from . import ficha_unica, provision
        ficha_unica.verificar(g("cedula"))
        if desde_instalacion:
            from . import ventas_campo as _vc
            vt_ = _vc.de_instalacion(desde_instalacion)
            if vt_ and vt_["tipo"] in _vc.PARA_CLIENTES:
                raise ValueError(f"Esta venta es «{_vc.TIPOS[vt_['tipo']]}»: se trabaja en la ficha que el cliente ya tiene, no se crea otra")
        cid_manual = int(g("id") or 0)
        if cid_manual and valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid_manual):
            raise ValueError(f"El ID de cliente {cid_manual} ya existe")
        nodo, perfil = int(g("nodo") or 0), int(g("idperfil") or 0)
        if not nodo:
            raise ValueError("Selecciona el Router")
        if not perfil:
            raise ValueError("Selecciona el Perfil de Internet")
        pppuser = g("pppuser")
        if pppuser and valor("SELECT COUNT(*) FROM tblservicios WHERE pppuser=:u", u=pppuser):
            raise ValueError("Ese usuario PPP ya existe")
        ips = [x for x in f.getlist("ip") if x.strip()]
        if g("tipoipv4") == "0" and not ips:
            raise ValueError("Con IP fija (Estática) selecciona una Red IPv4 y una IP")
        if ips:
            ocupadas = _usadas() & set(ips)
            if ocupadas:
                raise ValueError("Esa IP ya está asignada: " + ", ".join(sorted(ocupadas)))
        cruce = provision.cruce(nodo, pppuser, ips[0] if ips else "")
        if cruce:
            raise ValueError(f"{cruce}, por ejemplo {ficha_unica.usuario_libre(g('cedula'), desde=2) if g('cedula') else 'otro nombre'}")
        plan = fila("SELECT plan, costo FROM perfiles WHERE id=:i", i=perfil)
        usuario = {"nombre": nombre, "cedula": g("cedula"), "direccion_principal": g("direccion_principal"), "telefono": g("telefono"),
                   "movil": g("movil"), "correo": g("correo"), "Vendedor": g("Vendedor"), "Telefonos": g("Telefonos"),
                   "origen": g("origen"), "codigo": g("codigo") or _azar(6), "estado": "ACTIVO", "pasarela": ""}
        if cid_manual:
            usuario["id"] = cid_manual
        fecha_fija = g("fecha_factura")
        cobro = {k: g(k) for k in ("zona", "tipo_estrato", "tipopago", "diapago", "diafactura", "impuesto", "corteautomatico", "meses",
                                   "invoice_electronic", "tipoaviso", "avisopantalla", "tiporecordatorio", "avisosms", "avisosms2", "avisosms3")}
        cobro.update(mora="on" if f.get("mora") else "", reconexion="on" if f.get("reconexion") else "",
                     fecha_factura=fecha_fija or "0000-00-00",
                     otros_impuestos=_phpser.dumps({1: g("imp1") or "0", 2: g("imp2") or "0", 3: g("imp3") or "0"}))
        red = g("redipv4")
        serv = {"nodo": nodo, "idperfil": perfil, "descripcion": g("descripcion") or plan["plan"],
                "costo": g("costo") if g("costo") not in ("", "0") else plan["costo"], "tipoipv4": g("tipoipv4") or "0",
                "redipv4": int(red.split("|")[0]) if red else 0, "ip": ",".join(ips), "mac": g("mac"), "pppuser": pppuser,
                "ppppass": g("ppppass"), "ppp_routes": g("ppp_routes"), "idnap": int(g("idnap") or 0), "portnap": int(g("portnap") or 0),
                "direccion": g("direccion"), "coordenadas": g("coordenadas"), "instalado": g("instalado") or date.today().isoformat(),
                "emisor": int(g("emisor") or 0), "ipap": g("ipap"), "antena": int(g("antena") or 0),
                "firewall_state": "on" if f.get("firewall_state") else "",
                "tiposervicio": "internet", "status_user": "OFFLINE"}
        with engine.begin():
            cid = crud.guardar("usuarios", "id", 0, crud.completar("usuarios", usuario))
            cid = cid_manual or cid
            if not serv["pppuser"]:
                serv["pppuser"] = f"{cid:010d}"
            crud.guardar("tblavisouser", "id", 0, crud.completar("tblavisouser", {**cobro, "cliente": cid}))
            nsid = crud.guardar("tblservicios", "id", 0, crud.completar("tblservicios", {**serv, "idcliente": cid}))
            if desde_instalacion:
                with engine.begin() as c:
                    c.execute(text("UPDATE instalaciones SET estate='INSTALADO', userid=:c, fecha_salida=CURDATE() WHERE id=:i"),
                              {"c": cid, "i": desde_instalacion})
        from . import cargos, promociones
        cargos.guardar(cid, g("monto_mora", "0"), g("monto_reconexion", "0"))
        _ins = str(serv.get("instalado") or "")
        promociones.al_guardar_servicio(int(nsid), cid, int(serv.get("idperfil") or 0),
                                        date.fromisoformat(_ins[:10]) if _ins > "1900" else date.today(), _op(request))
        mk_txt = provision.seguro(provision.alta, int(nsid))
        crud.log(cid, _op(request), f"Nuevo cliente registrado ({nombre})" + (" desde Instalaciones" if desde_instalacion else "")
                 + f" - usuario {serv.get('pppuser')}, IP {serv.get('ip') or '-'}" + (f" | {mk_txt}" if mk_txt else ""))
        if f.get("prorrateo") and int(cobro.get("diafactura") or 0) > 0:
            pf = factura_prorrateada(cid)
            if pf == "pendiente":
                crud.log(cid, _op(request), "Instalado después de la facturación del mes: los días de instalación se suman a la siguiente factura")
            elif pf:
                crud.log(cid, _op(request), f"Factura prorrateada creada - Nº: {pf}")
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}) if f.get("__ajax") else \
            _ir(f"/clientes/nuevo?desde_instalacion={desde_instalacion}", error=str(e))
    destino = f"/clientes/{cid}"
    if desde_instalacion:  # venta de ERP › Ventas: vuelve a la venta para asignar técnico y horario
        from . import ventas_campo
        vta = ventas_campo.de_instalacion(desde_instalacion)
        if vta:
            ventas_campo.sincronizar(forzar=True)
            destino = f"/erp/campo/{int(vta['id'])}"
    from . import acceso as _ac
    if not _ac.puede(request.state.op, "GET", destino):  # sin permiso para la venta del ERP o la ficha: vuelve a Instalaciones
        destino = f"/clientes/{cid}" if _ac.puede(request.state.op, "GET", f"/clientes/{cid}") else "/instalaciones"
    msg = "Cliente registrado" + (": recursos asignados a la venta" if destino.startswith("/erp") else "")
    if provision.fallo(mk_txt):  # el usuario quedó en el sistema pero no en el router: avisarlo claro
        err = f"{msg}, PERO {mk_txt}"
        if f.get("__ajax"):
            return JSONResponse({"ok": True, "url": f"{destino}?error=" + quote(err)})
        return _ir(destino, error=err)
    if mk_txt:
        msg += f". {mk_txt}"
    if f.get("__ajax"):
        return JSONResponse({"ok": True, "url": f"{destino}?ok=" + quote(msg)})
    return _ir(destino, ok=msg)


# ---------------------------------------------------------------- edición
@r.get("/clientes/{cid:int}/editar")
def editar(request: Request, cid: int):
    v = {**(fila("SELECT * FROM usuarios WHERE id=:i", i=cid) or {}),
         **(fila("SELECT * FROM tblavisouser WHERE cliente=:i", i=cid) or {})}
    return _pagina(request, "form.html", titulo=f"Editar cliente · {v.get('nombre', '')}", valores=v,
                   volver=f"/clientes/{cid}", grupos=[("Datos del cliente", _campos_datos()),
                                                      ("Facturación y Notificaciones", _campos_cobro())])


@r.post("/clientes/{cid:int}/editar")
async def editar_guardar(request: Request, cid: int):
    form = await request.form()
    try:
        crud.guardar("usuarios", "id", cid, crud.valores_form(_campos_datos(), form))
        cobro = crud.valores_form(_campos_cobro(), form)
        aid = valor("SELECT id FROM tblavisouser WHERE cliente=:i", i=cid)
        crud.guardar("tblavisouser", "id", aid or 0, cobro if aid else crud.completar("tblavisouser", {**cobro, "cliente": cid}))
        crud.log(cid, _op(request), "Datos del cliente Actualizados")
    except Exception as e:  # noqa: BLE001
        return _ir(f"/clientes/{cid}/editar", error=str(e))
    return _ir(f"/clientes/{cid}", ok="Cambios guardados")


@r.post("/clientes/{cid:int}/estado/{accion}")
async def cambiar_estado(request: Request, cid: int, accion: str):
    form = await request.form()
    nuevo = {"suspender": "SUSPENDIDO", "activar": "ACTIVO", "retirar": "RETIRADO"}.get(accion)
    if not nuevo:
        return _ir(f"/clientes/{cid}", error="Acción no válida")
    from . import comisiones as _cm
    _recupera = nuevo == "ACTIVO" and _cm.es_recuperacion(cliente_id=cid)
    from . import provision
    mk_txt = ""
    if nuevo == "RETIRADO":
        mk_txt = "; ".join(t for t in (provision.seguro(provision.baja, int(x["id"])) for x in filas("SELECT id FROM tblservicios WHERE idcliente=:i", i=cid)) if t)
    from . import ordenes as _od, recojo as _rc
    _rc.tablas()
    _od.tablas()
    with engine.begin() as c:
        if nuevo == "RETIRADO":
            _rc.al_retirar(c, cid)  # orden de recojo con la ONU de sus servicios, antes de borrarlos
        c.execute(text("UPDATE usuarios SET estado=:e WHERE id=:i"), {"e": nuevo, "i": cid})
        if nuevo == "SUSPENDIDO":
            c.execute(text("UPDATE tblavisouser SET fecha_suspendido=NOW() WHERE cliente=:i"), {"i": cid})
        if nuevo == "RETIRADO":
            import json as _j
            servs = [dict(x._mapping) for x in c.execute(text("SELECT id, idperfil, nodo, pppuser, ip, costo, descripcion, onu_sn FROM tblservicios WHERE idcliente=:i"), {"i": cid})]
            c.execute(text("UPDATE tblavisouser SET fecha_retirado=CURDATE(), data_retirado=:d WHERE cliente=:i"),
                      {"d": _j.dumps(servs, default=str), "i": cid})
            c.execute(text("DELETE FROM tblservicios WHERE idcliente=:i"), {"i": cid})
            c.execute(text("UPDATE almacen SET userid=0, estado='disponible', fecha_salida='0000-00-00' WHERE userid=:i AND estado='comodato'"), {"i": cid})
            if form.get("instalacion"):
                c.execute(text("DELETE FROM instalaciones WHERE userid=:i"), {"i": cid})
    from .recojo import barrido_fondo; barrido_fondo()  # noqa: E702
    texto = {"SUSPENDIDO": "Servicio Suspendido", "ACTIVO": "Servicio Activado", "RETIRADO": "Cliente Retirado"}[nuevo]
    if nuevo != "RETIRADO":
        __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)
    if nuevo != "RETIRADO":
        mk_txt = provision.seguro(provision.estado_cliente, cid, nuevo == "SUSPENDIDO")
    crud.log(cid, _op(request), texto + (f" | {mk_txt}" if mk_txt else " (pendiente de aplicar en el MikroTik)"))
    # desde la Lista Usuarios se vuelve a la misma lista con sus filtros (solo cambia el estado de esa fila)
    from urllib.parse import urlsplit as _us
    destino = crud.volver_ref(request, f"/clientes/{cid}") if _us(request.headers.get("referer", "")).path == "/clientes" else f"/clientes/{cid}"
    if _recupera and _cm._puede(request, "gestion"):
        destino = f"/clientes/{cid}?gc=recuperacion"
    return _ir(destino, ok=f"{texto}. " + (mk_txt if mk_txt else "Aún no se aplica en el MikroTik."))


@r.get("/clientes/{cid:int}/servicios.json")
def servicios_json(cid: int):
    from fastapi.responses import JSONResponse
    sv = filas("SELECT s.descripcion, p.plan, s.ip, s.coordenadas FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:i", i=cid)
    u = fila("SELECT direccion_principal FROM usuarios WHERE id=:i", i=cid) or {}
    return JSONResponse({"servicios": sv, "direccion": u.get("direccion_principal", ""),
                         "url_portal": valor("SELECT value FROM tblconfiguration WHERE setting='url_portal'") or ""})


# ---------------------------------------------------------------- servicios
def _venta_inst(iid: int, cid: int, sid: int = 0) -> dict:
    """El pre registro (y su venta) que se atiende sobre la ficha `cid`; ValueError si ya se atendió o no es de ese cliente."""
    from . import ficha_unica, ventas_campo as _vc
    i = fila("SELECT * FROM instalaciones WHERE id=:i", i=int(iid))
    if not i or i["estate"] != "PENDIENTE":
        raise ValueError("Ese pre registro ya se atendió o no existe")
    v = _vc.de_instalacion(int(iid)) or {}
    doc = valor("SELECT cedula FROM usuarios WHERE id=:c", c=int(cid))
    if int(v.get("cliente_id") or 0) != int(cid) and ficha_unica.limpio(doc) != ficha_unica.limpio(i["cedula"]):
        raise ValueError("Ese pre registro es de otro cliente")
    if v.get("servicio_id"):
        raise ValueError(f"La venta Nº {v['id']} ya tiene su servicio")
    if sid and v.get("tipo") != "migracion":
        raise ValueError("Solo una migración cambia un servicio que ya existe: para esta venta agrega un servicio nuevo")
    return {"inst": int(iid), "venta_id": int(v.get("id") or 0), "tipo": v.get("tipo") or "", "tipo_txt": _vc.TIPOS.get(v.get("tipo") or "", "Instalación"),
            "perfil_id": int(v.get("perfil_id") or 0), "direccion": i["direccion"] or "", "coordenadas": v.get("coordenadas") or "", "notas": _vc.obs_operador(i["notas"])}


@r.get("/clientes/{cid:int}/servicios/nuevo")
@r.get("/clientes/{cid}/servicios/{sid:int}")
def servicio_form(request: Request, cid: int, sid: int = 0, inst: int = 0, puesto: dict | None = None, error: str = ""):
    from . import ficha_unica
    v = fila("SELECT * FROM tblservicios WHERE id=:i AND idcliente=:c", i=sid, c=cid) if sid else {
        "tipoipv4": "1", "instalado": date.today().isoformat()}
    if v and v.get("instalado") and not isinstance(v["instalado"], str):
        v["instalado"] = v["instalado"].isoformat() if str(v["instalado"]) > "1900" else ""
    v = dict(v or {})
    cli = fila("SELECT cedula, direccion_principal, nombre, estado FROM usuarios WHERE id=:i", i=cid) or {}
    libre = ficha_unica.usuario_libre(cli.get("cedula"), cid)
    if not sid:
        v.update({"pppuser": libre, "ppppass": cli.get("cedula") or _azar(6), "costo": "",
                  "direccion": cli.get("direccion_principal") or "", "antena": 0, "snmp_comunidad": "public"})
    # viene de una venta (Instalaciones › Aceptar): plan, dirección y ubicación de la venta sobre la ficha que ya existe
    try:
        vt = _venta_inst(inst, cid, sid) if inst else None
    except ValueError as e:
        return _ir(f"/clientes/{cid}?tab=servicios", error=str(e))
    ctx_v = None
    if vt:
        plan_v = fila("SELECT id, plan, costo, descripcion FROM perfiles WHERE id=:i", i=vt["perfil_id"] or 0) or {}
        ctx_v = {**vt, "plan": plan_v.get("plan") or "", "plan_costo": plan_v.get("costo") or 0,
                 "antes": valor("SELECT plan FROM perfiles WHERE id=:i", i=v.get("idperfil") or 0) if sid else ""}
        if plan_v:
            v.update(idperfil=plan_v["id"], costo=plan_v["costo"], descripcion=plan_v["descripcion"] or plan_v["plan"])
        if not sid:
            v.update(tipoipv4="0", direccion=vt["direccion"] or v["direccion"], coordenadas=vt["coordenadas"] or "",
                     nodo=valor("SELECT nodo FROM tblservicios WHERE idcliente=:c ORDER BY id DESC LIMIT 1", c=cid) or 0)
    if puesto:
        v.update(puesto)
    from . import promociones
    promo = promociones.de_servicios([sid]).get(sid) if sid else None
    planes_promo = {int(x["idperfil"]): promociones.texto_condicion(x) + (f" · contrato {x['permanencia']} meses" if int(x["permanencia"] or 0) else "")
                    for x in filas("SELECT * FROM iw_promociones WHERE es_plan=1 AND activo=1")}
    from .main import pagina
    return pagina(request, "servicio.html", ok=request.query_params.get("ok", ""), error=error or request.query_params.get("error", ""),
                   vt=ctx_v, ficha={**cli, "id": cid, "deuda": ficha_unica.deuda(cid)}, v=v, sid=sid, cid=cid, promo=promo, planes_promo=planes_promo,
                   promo_txt=promociones.texto_condicion(promo) if promo else "", promo_est=promociones.estado(promo) if promo else {},
                   pops=filas("SELECT id, nodo FROM server ORDER BY id"),
                   planes=filas("SELECT id, plan, costo, descripcion, id_mikrotik FROM perfiles WHERE is_disabled=0 OR id=:p ORDER BY plan",
                                p=v.get("idperfil") or 0),
                   naps=filas("SELECT id, descripcion, puertos, puertoinicio FROM nap ORDER BY descripcion"),
                   emisores=filas("SELECT id, nombre FROM emisores ORDER BY nombre"),
                   sug_user=libre, dir_cliente=cli.get("direccion_principal") or "")


@r.post("/clientes/{cid:int}/servicios/nuevo")
@r.post("/clientes/{cid}/servicios/{sid:int}")
async def servicio_guardar(request: Request, cid: int, sid: int = 0, inst: int = 0):
    from . import ficha_unica
    form, sid0, vt = await request.form(), sid, None
    try:
        serv = crud.valores_form(_campos_servicio(), form)
        vt = _venta_inst(inst, cid, sid) if inst else None
        if valor("SELECT COUNT(*) FROM tblservicios WHERE pppuser=:u AND id<>:i", u=serv["pppuser"], i=sid):
            raise ValueError("Ese usuario PPP ya existe" + ("" if sid else f". Está libre {ficha_unica.usuario_libre(valor('SELECT cedula FROM usuarios WHERE id=:i', i=cid), cid)}"))
        plan = fila("SELECT plan, costo FROM perfiles WHERE id=:i", i=serv["idperfil"])
        if not plan:
            raise ValueError("Selecciona el Perfil de Internet")
        if serv.get("costo") in ("", "0"):
            serv["costo"] = plan["costo"]
        serv["descripcion"] = serv.get("descripcion") or plan["plan"]
        from . import provision, comisiones as _cm
        gc = ""
        if sid:
            antes = fila("SELECT s.*, p.plan FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.id=:i", i=sid) or {}
            crud.guardar("tblservicios", "id", sid, serv)
            cambios = []
            if str(antes.get("idperfil")) != str(serv.get("idperfil")):
                cambios.append(f"Cambio de plan de {antes.get('plan') or antes.get('idperfil')} a {plan['plan']}")
                ant_costo = valor("SELECT costo FROM perfiles WHERE id=:i", i=antes.get("idperfil") or 0) or 0
                if float(plan["costo"] or 0) > float(ant_costo):
                    gc = f"&gc=cambio_plan&gs={sid}&ga={int(antes.get('idperfil') or 0)}"
            for k, et in (("ip", "IP"), ("nodo", "Router"), ("pppuser", "Usuario PPP"), ("costo", "Costo")):
                if k in serv and str(antes.get(k) or "") != str(serv.get(k) or ""):
                    cambios.append(f"{et}: de {antes.get(k) or '-'} a {serv.get(k) or '-'}")
            if "ppppass" in serv and str(antes.get("ppppass") or "") != str(serv.get("ppppass") or ""):
                cambios.append("Clave PPP cambiada")
            mk_txt = provision.seguro(provision.actualizar, sid, antes)
            crud.log(cid, _op(request), "Servicio Editado" + (" - " + "; ".join(cambios) if cambios else "") + (f" | {mk_txt}" if mk_txt else ""))
        else:
            cruce = provision.cruce(serv.get("nodo"), serv.get("pppuser"), serv.get("ip"))
            if cruce:
                raise ValueError(f"{cruce}, por ejemplo {ficha_unica.usuario_libre(valor('SELECT cedula FROM usuarios WHERE id=:i', i=cid), cid, 2)}")
            recupera = _cm.es_recuperacion(cliente_id=cid)
            # el cliente retirado que vuelve: se reabre SU ficha, con sus facturas, pagos e historial (Julio 22/12)
            with engine.begin() as c:
                vuelve = ficha_unica.reabrir(c, cid, fila("SELECT * FROM instalaciones WHERE id=:i", i=inst) if inst else None)
            if vuelve:
                crud.log(cid, _op(request), "Cliente reactivado: vuelve con un servicio nuevo sobre su misma ficha (conserva facturas, pagos e historial)")
            nsid = crud.guardar("tblservicios", "id", 0, crud.completar("tblservicios", {
                **serv, "idcliente": cid, "tiposervicio": "internet", "status_user": "OFFLINE"}))
            sid = int(nsid)
            if recupera:
                gc = f"&gc=recuperacion&gs={sid}"
            mk_txt = provision.seguro(provision.alta, int(nsid))
            crud.log(cid, _op(request), f"Nuevo servicio Agregado - Plan {plan['plan']}, IP {serv.get('ip') or '-'}, usuario {serv.get('pppuser')}"
                     + (f" | {mk_txt}" if mk_txt else ""))
        # plan promocional: la promoción se asigna sola con el plan (Servicios › Internet › Planes promocionales)
        from . import promociones
        ini = str(serv.get("instalado") or "")
        promociones.al_guardar_servicio(int(sid), cid, int(serv["idperfil"]),
                                        date.fromisoformat(ini[:10]) if ini > "1900" else date.today(), _op(request))
        if not sid0 and vuelve and form.get("prorrateo"):  # igual que un cliente nuevo: los días hasta su próximo pago
            pf = factura_prorrateada(cid)
            if pf == "pendiente":
                crud.log(cid, _op(request), "Instalado después de la facturación del mes: los días de instalación se suman a la siguiente factura")
            elif pf:
                crud.log(cid, _op(request), f"Factura prorrateada creada - Nº: {pf}")
        if vt:
            from . import ventas_campo as _vc
            _vc.vincular_servicio(vt, inst, cid, int(sid), _op(request))
            gc = ""  # la comisión de esta venta ya la lleva la venta
    except Exception as e:  # noqa: BLE001
        if sid != sid0:  # el servicio ya quedó creado: se avisa en la ficha, no se repite el formulario
            return _ir(f"/clientes/{cid}?tab=servicios", error=f"El servicio Nº {sid} quedó guardado, pero falló un paso: {e}")
        return servicio_form(request, cid, sid0, inst, puesto={k: x for k, x in form.items() if isinstance(x, str) and k != "prorrateo"}, error=str(e))
    if not _cm._puede(request, "gestion"):
        gc = ""
    if vt and vt.get("venta_id"):
        from . import acceso as _ac
        if _ac.puede(request.state.op, "GET", f"/erp/campo/{vt['venta_id']}"):
            t_ = "Recursos asignados a la venta en la ficha del cliente" + (f". {mk_txt}" if mk_txt else "")
            return _ir(f"/erp/campo/{vt['venta_id']}", **({"error": t_} if provision.fallo(mk_txt) else {"ok": t_}))
    if provision.fallo(mk_txt):
        return _ir(f"/clientes/{cid}?tab=servicios{gc}", error=f"Servicio guardado, PERO {mk_txt}")
    return _ir(f"/clientes/{cid}?tab=servicios{gc}", ok="Servicio guardado" + (f". {mk_txt}" if mk_txt else ""))


@r.post("/clientes/{cid}/servicios/{sid:int}/mikrotik")
def servicio_mikrotik(request: Request, cid: int, sid: int):
    """Crear o actualizar en MikroTik (Julio, 07/12 y 22/12): crea el usuario si falta o le deja el plan y la IP de la ficha; si no se puede, dice el motivo."""
    from . import provision
    if not valor("SELECT COUNT(*) FROM tblservicios WHERE id=:i AND idcliente=:c", i=sid, c=cid):
        return _ir(f"/clientes/{cid}?tab=servicios", error="Servicio no encontrado")
    mk_txt = provision.seguro(provision.alinear, sid) or "MikroTik: no se hizo ningún cambio"
    crud.log(cid, _op(request), f"Crear o actualizar en MikroTik (servicio {sid}) | {mk_txt}")
    if provision.fallo(mk_txt) or "no se hizo" in mk_txt:
        return _ir(f"/clientes/{cid}?tab=servicios", error=mk_txt)
    return _ir(f"/clientes/{cid}?tab=servicios", ok=mk_txt)


@r.post("/clientes/{cid}/servicios/{sid:int}/eliminar")
def servicio_eliminar(request: Request, cid: int, sid: int):
    from . import provision
    mk_txt = provision.seguro(provision.baja, sid) if valor("SELECT COUNT(*) FROM tblservicios WHERE id=:i AND idcliente=:c", i=sid, c=cid) else ""
    with engine.begin() as c:
        c.execute(text("DELETE FROM tblservicios WHERE id=:i AND idcliente=:c"), {"i": sid, "c": cid})
    crud.log(cid, _op(request), "Servicio Eliminado" + (f" | {mk_txt}" if mk_txt else ""))
    return _ir(f"/clientes/{cid}?tab=servicios", ok="Servicio eliminado")


# ---------------------------------------------------------------- Instalaciones
ESTADOS_INST = ["PENDIENTE", "INSTALADO", "NO INSTALADO", "RETIRADO"]


def _campos_inst(nuevo: bool = True, actual: int = 0):
    """Como «Nuevo Registro» / «Editar Registro» de MikroWISP (etiquetas arriba).
    Asignar técnico: solo técnicos del ERP con usuario (Julio, 07/12); se conserva el ya asignado."""
    from . import ventas_campo as vc
    tecnicos = [("0", "")] + [(str(x["id"]), f"{x['nombre']} ({x['username']})") for x in vc._tecnicos(actual)]
    cs = [Campo("cedula", "Nº Identificación", requerido=True, placeholder="cedula cliente", nota="CEDULA,DNI,RUC,CUIT,NIT,SAT,RUT,RTN,ETC."),
          Campo("cliente", "Nombres y Apellidos", requerido=True, placeholder="nombre del cliente"),
          Campo("direccion", "Dirección", requerido=True, placeholder="domicilio del cliente"),
          Campo("telefono", "Telefono Casa", placeholder="telefono casa"), Campo("movil", "Telefono Móvil", placeholder="telefono celular"),
          Campo("email", "Correo", "correo", placeholder="correo cliente"), Campo("Vendedor", "Vendedor", placeholder="Vendedor"),
          Campo("Telefonos", "Telefonos", placeholder="Telefonos"), Campo("origen", "origen", placeholder="origen"),
          Campo("fecha_instalacion", "Fecha y Hora de instalación", "fechahora", requerido=nuevo),
          Campo("zona", "Ubicación", "select", _zonas()), Campo("idtecnico", "Asignar técnico", "select", tecnicos)]
    if not nuevo:  # en Inventa ISP se puede cambiar el estado desde aquí
        cs.append(Campo("estate", "Estado", "select", [(e, e) for e in ESTADOS_INST]))
    return cs + [Campo("notas", "Observaciones", "area", placeholder="notas ...")]


@r.get("/instalaciones")
def instalaciones(request: Request, tab: str = "registro", desde: str = "", hasta: str = ""):
    from datetime import timedelta
    hoy = date.today()
    # como MikroWISP: desde hace un mes hasta fin del mes siguiente
    desde = desde or (hoy.replace(day=1) - timedelta(days=1)).replace(day=min(hoy.day, 28)).isoformat()
    hasta = hasta or ((hoy.replace(day=1) + timedelta(days=62)).replace(day=1) - timedelta(days=1)).isoformat()
    pest = [("registro", f"/instalaciones?desde={desde}&hasta={hasta}", "Registro"),
            ("instalaciones", f"/instalaciones?tab=instalaciones&desde={desde}&hasta={hasta}", "Instalaciones")]
    barra = (f'<form class="grupo" onchange="this.submit()" style="margin:0"><input type="hidden" name="tab" value="{tab}">'
             f'<input class="f" type="date" name="desde" value="{desde}"><span class="al">al</span><input class="f" type="date" name="hasta" value="{hasta}"></form>')
    base = ("SELECT i.id, i.cliente, z.zona, i.fecha_ingreso, i.cedula, i.fecha_instalacion, i.telefono, i.movil, i.email, "
            "i.direccion, i.notas, i.Vendedor, i.Telefonos, i.origen, l.username tecnico, l.nombre tecnico_nombre, i.estate, i.userid FROM instalaciones i "
            "LEFT JOIN zonas z ON z.id=i.zona LEFT JOIN login l ON l.id=i.idtecnico ")
    if tab == "instalaciones":
        from . import acceso as _acc
        _rr = _acc.sql_routers(request.state.op, "i.userid", sin_cliente_ok=True)
        lista = filas(base + "WHERE i.estate<>'PENDIENTE' AND i.fecha_ingreso BETWEEN :d AND :h " + (f"AND {_rr} " if _rr else "")
                      + "ORDER BY i.id DESC", d=desde, h=hasta)
        colores = {"INSTALADO": "#43a047", "NO INSTALADO": "#e05545", "RETIRADO": "#b6c2c9"}
        for x in lista:
            x["estate_color"] = colores.get(x["estate"])
        from html import escape as _esc
        # el coordinador abre la pantalla del técnico desde la fila (Julio, 18/12)
        ver_tec = _acc.puede(request.state.op, "GET", "/erp/tecnico/1")
        ventas = {}
        if ver_tec and lista:
            ids = ",".join(str(int(x["id"])) for x in lista)
            ventas = {int(v["instalacion_id"]): int(v["id"]) for v in filas(
                f"SELECT id, instalacion_id FROM iw_erp_ventas WHERE instalacion_id IN ({ids})")}
        for x in lista:
            x["finst"] = _fdmy(x["fecha_instalacion"])
            x["venta_id"] = ventas.get(int(x["id"]))
            # al pasar el mouse sobre el usuario (DNI) del técnico se ve su nombre; con la venta, abre su pantalla
            if x["tecnico"] and x["venta_id"]:
                x["tecnico_h"] = (f'<a href="/erp/tecnico/{x["venta_id"]}" title="Ver la pantalla del técnico ({_esc(x["tecnico_nombre"] or "")})" '
                                  f'style="border-bottom:1px dotted currentColor">{_esc(x["tecnico"])}</a>')
            else:
                x["tecnico_h"] = (f'<span title="{_esc(x["tecnico_nombre"] or "")}" style="cursor:help;border-bottom:1px dotted currentColor">{_esc(x["tecnico"])}</span>'
                                  if x["tecnico"] else "")
        return _pagina(request, "lista.html", titulo="Instalaciones", pk="id", filas=lista, barra=barra, pestanas=pest, pestana="instalaciones",
                       columnas=[("id", "ID", ""), ("cliente", "Cliente", ""), ("tecnico_h", "Técnico", "html"), ("zona", "Ubicación", ""),
                                 ("fecha_ingreso", "Fecha", "fecha"), ("cedula", "Nº Cedula", ""), ("finst", "Fecha Instalación", ""),
                                 ("telefono", "Teléfono", ""), ("movil", "Móvil", ""), ("email", "Correo", ""), ("direccion", "Dirección", ""),
                                 ("notas", "Notas", ""), ("estate", "Estado", "lbl"), ("Vendedor", "Vendedor", ""), ("origen", "origen", "")],
                       ocultas=["origen"],
                       url_editar="/instalaciones/{id}",
                       acciones=([{"url": "/erp/tecnico/{venta_id}", "titulo": "Pantalla del técnico", "icono": "fa-solid fa-helmet-safety", "si": "venta_id"}] if ver_tec else [])
                       + [{"url": "/instalaciones/{id}/hoja", "titulo": "Imprimir hoja de instalación", "icono": "fa-solid fa-print"}])
    lista = filas(base + "WHERE i.estate='PENDIENTE' AND i.fecha_ingreso BETWEEN :d AND :h ORDER BY i.id DESC", d=desde, h=hasta)
    for x in lista:
        x["finst"] = _fdmy(x["fecha_instalacion"])
    return _pagina(request, "lista.html", titulo="Instalaciones", pk="id", filas=lista, barra=barra, pestanas=pest, pestana="registro",
                   columnas=[("id", "ID", ""), ("cliente", "Cliente", ""), ("zona", "Ubicación", ""), ("fecha_ingreso", "Fecha", "fecha"),
                             ("cedula", "Nº Cedula", ""), ("finst", "Fecha Instalación", ""), ("telefono", "Teléfono", ""),
                             ("movil", "Móvil", ""), ("email", "Correo", ""), ("direccion", "Dirección", ""), ("notas", "Notas", ""),
                             ("Vendedor", "Vendedor", ""), ("Telefonos", "Telefonos", ""), ("origen", "origen", "")],
                   ocultas=["Telefonos", "origen"], url_nuevo="/instalaciones/nuevo",
                   acciones=[{"post": "/instalaciones/{id}/eliminar", "titulo": "Eliminar", "icono": "fa-regular fa-trash-can",
                              "confirma": "¿Eliminar este pre registro de instalación?"},
                             {"url": "/instalaciones/{id}", "titulo": "Editar", "icono": "fa-regular fa-pen-to-square", "modal": "md"},
                             {"url": "/instalaciones/{id}/aceptar", "titulo": "Aceptar instalación (asignar recursos)",
                              "icono": "fa-regular fa-circle-check"}])


def _fdmy(v) -> str:
    """Fecha y hora como MikroWISP: 07/11/2026 08:40:00."""
    if hasattr(v, "strftime"):
        return v.strftime("%d/%m/%Y %H:%M:%S")
    t = str(v or "")
    return "" if not t or t.startswith("0000") else (f"{t[8:10]}/{t[5:7]}/{t[:4]}{t[10:19]}" if len(t) >= 10 and t[4] == "-" else t)


@r.post("/instalaciones/{iid:int}/eliminar")
def instalacion_eliminar(request: Request, iid: int):
    crud.eliminar("instalaciones", "id", iid)
    return _ir("/instalaciones", ok="Pre registro eliminado")


@r.get("/instalaciones/{iid:int}/hoja")
def hoja_instalacion(request: Request, iid: int):
    from fastapi.responses import HTMLResponse
    from .plantillas import formato, render
    p = formato("instalacion")
    i = fila("SELECT i.*, z.zona nzona, l.nombre ntecnico FROM instalaciones i LEFT JOIN zonas z ON z.id=i.zona "
             "LEFT JOIN login l ON l.id=i.idtecnico WHERE i.id=:i", i=iid) or {}
    emp = crud.ajustes_leer(["nombre_empresa", "direccion_empresa", "telefono_empresa", "ruc_empresa"])
    datos = {**emp, "nombre_cliente": i.get("cliente", ""), "cedula_cliente": i.get("cedula", ""),
             "direccion_principal_cliente": i.get("direccion", ""), "telefono_cliente": i.get("telefono", ""),
             "movil_cliente": i.get("movil", ""), "email_cliente": i.get("email", ""), "ubicacion": i.get("nzona", ""),
             "tecnico": i.get("ntecnico", ""), "nombre_tecnico": i.get("ntecnico", "") or "", "observaciones": i.get("notas", ""), "barcode": iid, "fecha_instalacion": str(i.get("fecha_instalacion", "")), "notas": i.get("notas", ""),
             "id_instalacion": iid}
    from .pdf import como_pdf
    return como_pdf(request, HTMLResponse(render((p or {}).get("html", "Sin plantilla 'instalacion'"), datos)), f"Hoja de instalación Nº {iid}")


# Julio 29/12: una instalación atrasada que se guarda con la misma fecha parecía reasignada. Al guardar con una fecha que ya pasó
# se pregunta la nueva con un calendario (por defecto hoy, misma hora) o se deja la anterior. Si no tenía fecha y se elige técnico, se propone hoy.
_JS_FECHA_VENCIDA = """(()=>{const i=document.querySelector('input[name=fecha_instalacion]'),t=document.querySelector('select[name=idtecnico]'),e=document.querySelector('select[name=estate]');
if(!i||!i.form)return;let listo=false;const p=n=>String(n).padStart(2,'0'),dia=()=>{const h=new Date();return h.getFullYear()+'-'+p(h.getMonth()+1)+'-'+p(h.getDate())};
if(t)t.addEventListener('change',()=>{if(+t.value&&!i.value)i.value=dia()+'T08:00'});
i.form.addEventListener('submit',ev=>{const v=i.value,hoy=dia();
if(listo||!v||v.slice(0,10)>=hoy||!t||!+t.value||(e&&e.value!=='PENDIENTE'&&e.value!=='INSTALADO'))return;
ev.preventDefault();const f=i.form,b=ev.submitter,d=v.slice(8,10)+'/'+v.slice(5,7)+'/'+v.slice(0,4);
iwConfirmar({titulo:'LA FECHA YA PASÓ',html:'Sigue con fecha <b>'+d+'</b>: al técnico le sale en «Atrasadas».<br>Elige la nueva fecha (por defecto, hoy):<br><br><input class="f" type="date" name="dia" value="'+hoy+'" min="'+hoy+'" style="width:180px;font-size:15px" onclick="try{this.showPicker()}catch(e){}"><br><br><input type="hidden" name="dejar" value=""><a href="javascript:;" style="color:#fff;text-decoration:underline" onclick="this.previousElementSibling.value=1;this.closest(\\'.jc\\').querySelector(\\'.jc-btn\\').click()">Dejarla con '+d+'</a>',boton:'<i class="fa-regular fa-calendar-check"></i> Guardar con la nueva fecha'})
.then(r=>{if(!r)return;if(!r.dejar)i.value=(r.dia>=hoy?r.dia:hoy)+(v.slice(10,16)||'T08:00');listo=true;f.requestSubmit?f.requestSubmit(b&&b.form===f?b:undefined):f.submit()})})})()"""


@r.get("/instalaciones/nuevo")
@r.get("/instalaciones/{iid:int}")
def instalacion_form(request: Request, iid: int = 0):
    from . import ventas_campo as vc
    v = fila("SELECT * FROM instalaciones WHERE id=:i", i=iid) if iid else {"fecha_instalacion": f"{date.today()} 08:00"}
    vt = vc.de_instalacion(iid) if iid else None
    extra_js = _JS_FECHA_VENCIDA if vt and vt["estado"] in ("preventa", "asignada", "reprogramada") else ""
    return _pagina(request, "form.html", extra_js=extra_js, titulo="Editar Registro" if iid else "Nuevo Registro", valores=v, apilado=True,
                   volver="/instalaciones", grupos=[("", _campos_inst(not iid, int((v or {}).get("idtecnico") or 0)))], boton="Guardar" if iid else "Registrar",
                   entre_html=vc.aviso_sin_acceso(request, vc.tecnicos_erp()[1], f"/instalaciones/{iid or 'nuevo'}" + ("?modal=1" if request.query_params.get("modal") == "1" else "")))


@r.post("/instalaciones/nuevo")
@r.post("/instalaciones/{iid:int}")
async def instalacion_guardar(request: Request, iid: int = 0):
    from . import ventas_campo as vc
    try:
        prev = int((fila("SELECT idtecnico FROM instalaciones WHERE id=:i", i=iid) or {}).get("idtecnico") or 0) if iid else 0
        d = crud.valores_form(_campos_inst(not iid, prev), await request.form())
        if int(d.get("idtecnico") or 0) and int(d["idtecnico"]) not in {x["id"] for x in vc._tecnicos(prev)}:
            raise ValueError("Elige un técnico del ERP con acceso (ERP › Personal)")
        if not iid:
            d.setdefault("estate", "PENDIENTE")
            d.setdefault("tipo_estrato", "4")
            d["fecha_ingreso"] = date.today().isoformat()
            d["idnodo"] = 0
            d["idvendedor"] = _op(request)
            iid = crud.guardar("instalaciones", "id", 0, crud.completar("instalaciones", d))
            crud.log(0, _op(request), f"Nuevo pre registro agregado ({d['cliente']})")
        else:
            antes = fila("SELECT * FROM instalaciones WHERE id=:i", i=iid) or {}
            f0 = str(antes.get("fecha_instalacion") or "0000-00-00 00:00:00")
            if not d["fecha_instalacion"] or d["fecha_instalacion"][:16] == f0[:16]:  # el calendario no lleva segundos: si no se tocó, queda la misma
                d["fecha_instalacion"] = f0 if d["fecha_instalacion"] else "0000-00-00 00:00:00"
            vt = vc.de_instalacion(iid)
            v0 = vc._venta(int(vt["id"])) if vt else None
            crud.guardar("instalaciones", "id", iid, d)
            return _ir("/instalaciones", ok=vc.tras_editar_instalacion(iid, antes, v0, {c.nombre: c.etiqueta for c in _campos_inst(False, prev)}, _op(request)))
    except Exception as e:  # noqa: BLE001
        return _ir(f"/instalaciones/{iid or 'nuevo'}", error=str(e))
    return _ir("/instalaciones", ok="Instalación guardada")


@r.get("/instalaciones/{iid:int}/aceptar")
def instalacion_aceptar(request: Request, iid: int):
    """Asignar recursos. Julio 22/12: si el documento ya tiene ficha no se crea otra: el servicio adicional (o el cliente que
    vuelve) agrega un servicio en su ficha, y la migración cambia el servicio que ya tiene."""
    from . import ficha_unica, ventas_campo as _vc
    i = fila("SELECT estate, userid, cedula FROM instalaciones WHERE id=:i", i=iid)
    if i and int(i["userid"] or 0):
        return _ir(f"/clientes/{int(i['userid'])}", ok="Esta instalación ya tiene cliente")
    if not i or i["estate"] != "PENDIENTE":
        return _ir("/instalaciones", error="Ese pre registro ya no está pendiente")
    v = _vc.de_instalacion(iid) or {}
    ficha = fila("SELECT id, nombre, estado FROM usuarios WHERE id=:c", c=int(v.get("cliente_id") or 0)) or ficha_unica.principal(i["cedula"])
    para = v.get("tipo") in _vc.PARA_CLIENTES
    if para and (not ficha or ficha["estado"] == "RETIRADO"):
        return _ir(f"/erp/campo/{v['id']}", error=f"«{_vc.TIPOS[v['tipo']]}» es solo para quien ya es cliente, y este documento "
                   + ("está retirado" if ficha else "no tiene ficha") + ": corrige el tipo de venta")
    if ficha:
        cid = int(ficha["id"])
        servs = filas("SELECT s.id, s.descripcion, s.costo, s.pppuser, s.direccion, p.plan FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil "
                      "WHERE s.idcliente=:c ORDER BY s.id", c=cid)
        if v.get("tipo") == "migracion" and servs:
            if len(servs) == 1:
                return RedirectResponse(f"/clientes/{cid}/servicios/{int(servs[0]['id'])}?inst={iid}", status_code=303)
            return _pagina(request, "inst_migrar.html", titulo="Elegir el servicio a migrar", ficha=ficha, servs=servs, iid=iid, venta=v,
                           plan=valor("SELECT plan FROM perfiles WHERE id=:i", i=v.get("perfil_id") or 0) or "")
        if v.get("tipo") == "migracion":
            return _ir(f"/erp/campo/{v['id']}", error="El cliente no tiene ningún servicio que migrar: cambia el tipo de venta a Servicio adicional")
        return RedirectResponse(f"/clientes/{cid}/servicios/nuevo?inst={iid}", status_code=303)
    return RedirectResponse(f"/clientes/nuevo?desde_instalacion={iid}", status_code=303)


# ---------------------------------------------------------------- Mapa, Anuncios, Contratos, Correos
@r.get("/mapa")
def mapa(request: Request, pop: int = 0, emisor: int = 0, zona: int = 0):
    """Mapa clientes como MikroWISP: mapa a pantalla completa y filtros Router / Emisor / Ubicación encima."""
    p, cond = {}, []
    if pop:
        cond.append("s.nodo=:p"); p["p"] = pop
    if emisor:
        cond.append("s.emisor=:em"); p["em"] = emisor
    if zona:
        cond.append("EXISTS (SELECT 1 FROM tblavisouser a WHERE a.cliente=u.id AND a.zona=:z)"); p["z"] = zona
    puntos = []
    for x in filas("SELECT u.id, u.nombre, u.estado, s.coordenadas, sv.nodo FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente "
                   "LEFT JOIN server sv ON sv.id=s.nodo WHERE s.coordenadas LIKE '%,%' AND u.estado<>'RETIRADO' "
                   + "".join(" AND " + c for c in cond), **p):
        try:
            la, lo = [float(v) for v in x["coordenadas"].split(",")[:2]]
            puntos.append({"id": int(x["id"]), "n": x["nombre"], "e": x["estado"], "r": x["nodo"], "la": la, "lo": lo})
        except ValueError:
            pass
    if not (pop or emisor or zona):
        for x in filas("SELECT descripcion, coordenadas FROM nap WHERE coordenadas LIKE '%,%'"):
            try:
                la, lo = [float(v) for v in x["coordenadas"].split(",")[:2]]
                puntos.append({"id": 0, "n": "NAP " + x["descripcion"], "e": "NAP", "r": "", "la": la, "lo": lo})
            except ValueError:
                pass
    return _pagina(request, "mapa.html", puntos=puntos, pop=pop, emisor=emisor, zona=zona,
                   pops=filas("SELECT id, nodo FROM server ORDER BY id"), emisores=filas("SELECT id, nombre FROM emisores ORDER BY nombre"),
                   zonas=filas("SELECT id, zona FROM zonas ORDER BY zona"))


@r.get("/correos")
def correos(request: Request, desde: str = "", hasta: str = "", estado: str = "", tipo: str = "", envio: str = ""):
    """Correos Enviados como MikroWISP (rango de fechas, selección múltiple, Acciones) más filtros de estado y tipo, totales
    y el estado «rebotado» que se lee de los avisos de rebote del buzón (Julio 24/12)."""
    from . import envio_correo
    from . import notificar as nt
    from .mensajes_enviados import EST_MAIL, _envio_cond
    nt.tablas()
    hoy = date.today()
    ini = hoy.replace(day=1)
    d = desde or ini.isoformat()
    h = hasta or ((ini + timedelta(days=32)).replace(day=1) - timedelta(days=1)).isoformat()
    p = {"d": d, "h": h}
    w = ["DATE(m.enviado) BETWEEN :d AND :h"]
    if estado in ("enviado", "rebote", "fallo", "pendiente", "cancelado"):
        w.append(f"({EST_MAIL})=:est")
        p["est"] = estado
    if tipo == "manual":
        w.append("i.tipo IS NULL")
    elif tipo:
        w.append("i.tipo=:tipo")
        p["tipo"] = tipo
    if envio:
        w.append(_envio_cond(envio, p, canal_mail=True))
    desde_q = ("FROM mail m LEFT JOIN usuarios u ON u.id=m.userid "
               "LEFT JOIN iw_msg_envios i ON i.canal='correo' AND i.cola_id=m.id AND i.cola_id>0 WHERE " + " AND ".join(w))
    lista = filas(f"SELECT m.id, u.nombre cliente, m.userid cliente_id, m.asunto, m.enviado fecha, m.mailremitente, m.maildestino, m.estado, "
                  f"m.log, i.tipo {desde_q} ORDER BY m.id DESC LIMIT 5000", **p)
    t = fila(f"SELECT COUNT(*) total, SUM(({EST_MAIL})='enviado') env, SUM(({EST_MAIL})='rebote') reb, SUM(({EST_MAIL})='fallo') err, "
             f"SUM(({EST_MAIL})='pendiente') pend {desde_q}", **p) or {}
    t = {k: int(t.get(k) or 0) for k in ("total", "env", "reb", "err", "pend")}
    reb = crud.ajustes_leer(["correo_rebote_ult", "correo_rebote_error"])
    tipos = [(x[0], x[1]) for x in nt.TIPOS] + [("manual", "Manual / sistema")]
    nombres = dict(tipos)
    for x in lista:
        x["tipo_n"] = nombres.get(x["tipo"] or "manual", x["tipo"])
    return _pagina(request, "correos.html", lista=lista, desde=d, hasta=h, estado=estado, tipo=tipo, envio=envio, t=t, tipos=tipos,
                   rebote=reb, envio_real=envio_correo.activo())


TAGS_CORREO = ["id_cliente", "nombre_cliente", "estado_cliente", "correo_cliente", "telefono_cliente", "movil_cliente", "cedula_cliente",
               "pasarela_cliente", "codigo_cliente", "direccion_principal_cliente", "Vendedor_cliente", "Telefonos_cliente",
               "origen_cliente", "diapago_cliente", "ubicacion_cliente", "deuda_cliente"]


def _correo_destinatarios(estado: str, grupo: str) -> list:
    cond, p = ["u.correo LIKE '%@%'"], {}
    if estado:
        cond.append("u.estado=:e"); p["e"] = estado
    if grupo.startswith("r") and grupo[1:].isdigit():
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.nodo=:g)"); p["g"] = int(grupo[1:])
    elif grupo.startswith("p") and grupo[1:].isdigit():
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.idperfil=:g)"); p["g"] = int(grupo[1:])
    elif grupo.startswith("z") and grupo[1:].isdigit():
        cond.append("EXISTS (SELECT 1 FROM tblavisouser a WHERE a.cliente=u.id AND a.zona=:g)"); p["g"] = int(grupo[1:])
    return filas("SELECT u.id, u.nombre, u.estado, u.correo, u.telefono, u.movil, u.cedula, u.codigo, u.direccion_principal "
                 f"FROM usuarios u WHERE {' AND '.join(cond)} ORDER BY u.id", **p)


@r.get("/correos/nuevo")
def correo_nuevo(request: Request):
    plantillas_ = filas("SELECT id, asuntofactura FROM formatos WHERE tipoaviso='email' ORDER BY id")
    remitentes = sorted({e.strip() for x in filas("SELECT value FROM tblconfiguration WHERE setting LIKE 'correo\\_%' AND value LIKE '%@%'")
                         for e in str(x["value"]).split(",") if "@" in e})
    grupos = {"Router": [(f"r{x['id']}", x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")],
              "Plan": [(f"p{x['id']}", x["plan"]) for x in filas("SELECT id, plan FROM perfiles WHERE is_disabled=0 ORDER BY plan")],
              "Ubicación": [(f"z{x['id']}", x["zona"]) for x in filas("SELECT id, zona FROM zonas ORDER BY zona")]}
    from .plantillas import limpiar
    base = fila("SELECT html FROM formatos WHERE tipoaviso='email' ORDER BY id LIMIT 1") or {}
    return _pagina(request, "correo_nuevo.html", plantillas_=plantillas_, remitentes=remitentes, grupos=grupos, tags=TAGS_CORREO,
                   html_inicial=limpiar(base.get("html") or ""))


@r.get("/correos/plantilla/{pid:int}")
def correo_plantilla(pid: int):
    from fastapi.responses import JSONResponse
    from .plantillas import limpiar
    p = fila("SELECT html, asuntofactura FROM formatos WHERE id=:i AND tipoaviso='email'", i=pid) or {}
    return JSONResponse({"html": limpiar(p.get("html") or ""), "asunto": p.get("asuntofactura") or ""})


@r.get("/correos/total")
def correo_total(estado: str = "", grupo: str = ""):
    from fastapi.responses import JSONResponse
    return JSONResponse({"n": len(_correo_destinatarios(estado, grupo))})


@r.post("/correos/nuevo")
async def correo_enviar(request: Request):
    form = await request.form()
    q = "?modal=1" if request.query_params.get("modal") == "1" else ""
    asunto, cuerpo = (form.get("asunto") or "").strip(), form.get("html") or ""
    if form.get("accion") == "plantilla":
        if not asunto:
            return _ir("/correos/nuevo" + q, error="Escribe el asunto: se usa como nombre de la plantilla")
        with engine.begin() as c:
            c.execute(text("INSERT INTO formatos (html, tipoaviso, asuntofactura, tamano, ancho, alto, posicion, descripcion) "
                           "VALUES (:h, 'email', :a, '', 0, 0, '', '')"), {"h": cuerpo, "a": asunto[:120]})
        return _ir("/correos/nuevo" + q, ok=f"Plantilla «{asunto[:60]}» guardada")
    if not asunto or not cuerpo.strip():
        return _ir("/correos/nuevo" + q, error="Falta el asunto o el contenido del correo")
    remitente = form.get("remitente") or ""
    hechos = 0
    with engine.begin() as c:
        for u in _correo_destinatarios(form.get("estado") or "", form.get("grupo") or ""):
            datos = {"id_cliente": u["id"], "nombre_cliente": u["nombre"], "estado_cliente": u["estado"], "correo_cliente": u["correo"],
                     "telefono_cliente": u["telefono"], "movil_cliente": u["movil"], "cedula_cliente": u["cedula"], "codigo_cliente": u["codigo"],
                     "direccion_principal_cliente": u["direccion_principal"]}
            b, a_ = cuerpo, asunto
            for k, v in datos.items():
                b, a_ = b.replace("{" + k + "}", str(v or "")), a_.replace("{" + k + "}", str(v or ""))
            c.execute(text("INSERT INTO mail (userid, asunto, cuerpo, adjunto, enviado, estado, mailremitente, maildestino, log, pdfpayu, facturaid) "
                           "VALUES (:u, :a, :b, '', NOW(), 'pendiente', :r, :d, 'En cola', '', 0)"),
                      {"u": u["id"], "a": a_[:250], "b": b, "r": remitente, "d": u["correo"].split(",")[0].strip()})
            hechos += 1
    return _ir("/correos", ok=f"{hechos} correos en cola" + (": salen en unos minutos" if _envio_on()
                                                    else " como PENDIENTE (el envío de correos está apagado en Ajustes)"))


def _envio_on() -> bool:
    from .envio_correo import activo
    return activo()


@r.post("/correos/reenviar")
async def correos_reenviar(request: Request):
    form = await request.form()
    ids = [int(x) for x in form.getlist("ids") if str(x).isdigit()][:2000]
    n = 0
    for mid in ids:
        m = fila("SELECT * FROM mail WHERE id=:i", i=mid)
        if m:
            d = {k: v for k, v in dict(m).items() if k != "id"}
            d.update(estado="pendiente", enviado=datetime.now(), log="En cola (reenvío)")
            crud.guardar("mail", "id", 0, d)
            n += 1
    return _ir("/correos", ok=f"{n} correos en cola para reenviar (pendiente)")


@r.get("/correos/{mid:int}")
def correo_ver(request: Request, mid: int):
    """Visor de correos como MikroWISP: asunto, remitente con iniciales, adjuntos y el correo ya diseñado."""
    import re as _re
    from fastapi.responses import HTMLResponse
    m = fila("SELECT m.*, u.nombre FROM mail m LEFT JOIN usuarios u ON u.id=m.userid WHERE m.id=:i", i=mid)
    if not m:
        return HTMLResponse("Correo no encontrado", status_code=404)
    cuerpo = m["cuerpo"] or ""
    if "&lt;" in cuerpo[:200]:  # MikroWISP guarda el HTML escapado
        cuerpo = html.unescape(cuerpo)
    cuerpo = cuerpo.replace('src="images/', 'src="/static/images/').replace("src='images/", "src='/static/images/")
    adjuntos = []
    for a in [x.strip() for x in (m["adjunto"] or "").split(",") if x.strip()]:
        nombre = a.rsplit("/", 1)[-1]
        num = _re.search(r"(\d+)", nombre)
        url = ""
        if num and nombre.lower().startswith("recibo"):
            fid = valor("SELECT nfactura FROM operaciones WHERE id=:i", i=int(num.group(1)))
            url = f"/facturas/{int(fid)}/recibo" if fid else ""
        elif num and nombre.lower().startswith(("factura", "comprobante")):
            url = f"/facturas/{int(num.group(1))}/pdf"
        adjuntos.append({"nombre": nombre, "url": url})
    if m.get("facturaid") and not adjuntos:
        adjuntos.append({"nombre": f"Factura-{int(m['facturaid']):08d}.pdf", "url": f"/facturas/{int(m['facturaid'])}/pdf"})
    nom = (m["nombre"] or m["maildestino"] or "?").split()
    iniciales = "".join(w[0] for w in nom[:2]).upper()
    fecha = m["enviado"].strftime("%d/%m/%Y %I:%M:%S %p").lower() if hasattr(m["enviado"], "strftime") else str(m["enviado"] or "")
    return _pagina(request, "correo_ver.html", m=m, cuerpo=cuerpo, adjuntos=adjuntos, iniciales=iniciales, fecha=fecha)


@r.post("/correos/{mid:int}/reenviar")
def correo_reenviar(request: Request, mid: int):
    m = fila("SELECT * FROM mail WHERE id=:i", i=mid)
    if not m:
        return _ir("/correos", error="Correo no encontrado")
    d = {k: v for k, v in dict(m).items() if k != "id"}
    d.update(estado="pendiente", enviado=datetime.now(), log="En cola (reenvío)")
    crud.guardar("mail", "id", 0, d)
    return _ir(crud.volver_ficha(request, "/correos"), ok="Correo en cola para reenviar (pendiente)")


@r.get("/contratos")
def contratos(request: Request, tab: str = "resumen", estado: str = "", zona: int = 0):
    pest = [("resumen", "/contratos", "RESUMEN"), ("contratos", "/contratos?tab=contratos", "CONTRATOS")]
    cond, p = ["1=1"], {}
    if estado != "" and estado.isdigit():
        cond.append("c.estado=:e"); p["e"] = int(estado)
    if zona:
        cond.append("EXISTS (SELECT 1 FROM tblavisouser a WHERE a.cliente=c.idcliente AND a.zona=:z)"); p["z"] = zona
    lista = filas("SELECT c.id, u.nombre cliente, c.fin, c.id numero, c.numero_externo, c.titulo, c.fecha, c.inicio, "
                  f"c.meses, c.firmado, c.estado FROM contratos c LEFT JOIN usuarios u ON u.id=c.idcliente WHERE {' AND '.join(cond)} ORDER BY c.id DESC", **p)
    _est = {0: ("espera", "Esperar Aprobación", "#e69a28"), 1: ("activo", "Activo", "#43a047"), 2: ("anulado", "Anulado", "#e05545"),
            3: ("finalizado", "Finalizado", "#2f6fd6")}
    for x in lista:
        x["est_n"] = int(x["estado"] or 0)
        k, t, col = _est.get(x["est_n"], ("espera", "Esperar Aprobación", "#e69a28"))
        x["clave"], x["estado"], x["estado_color"] = k, t, col
        x["meses"] = f"{x['meses']} Meses" if int(x["meses"] or 0) else "Indefinido"
    if tab == "contratos":
        barra = ('<form onchange="this.submit()" style="display:flex;gap:6px;margin:0"><input type="hidden" name="tab" value="contratos">'
                 '<label class="sel-et"><small>ESTADO</small><select class="f" name="estado"><option value="">Cualquier</option>' +
                 "".join(f'<option value="{k}" {"selected" if str(k) == estado else ""}>{v[1]}</option>' for k, v in _est.items()) +
                 '</select></label><label class="sel-et"><small>Zona</small><select class="f" name="zona"><option value="0">Cualquiera</option>' +
                 "".join(f'<option value="{z["id"]}" {"selected" if z["id"] == zona else ""}>{z["zona"]}</option>' for z in filas("SELECT id, zona FROM zonas ORDER BY zona")) +
                 '</select></label></form><style>.sel-et{position:relative}.sel-et small{position:absolute;top:-1px;left:10px;font-size:9px;color:#b86e00;'
                 'text-transform:uppercase}.sel-et .f{padding-top:10px;height:34px}</style>')
        return _pagina(request, "lista.html", titulo="Contratos", pk="id", filas=lista, pestanas=pest, pestana="contratos", barra=barra,
                       columnas=[("id", "Nº", ""), ("numero_externo", "Nº Externo", ""), ("cliente", "Cliente", ""), ("titulo", "Título", ""),
                                 ("fecha", "Creado", ""), ("inicio", "Inicio", ""), ("fin", "Finaliza", ""),
                                 ("meses", "Duración", ""), ("firmado", "Firmado", ""), ("estado", "Estado", "lbl")])
    cuenta = {k: sum(1 for x in lista if x["clave"] == k) for k in ("espera", "activo", "anulado", "finalizado")}
    hoy = date.today()
    # serie mensual del año: contratos activos/finalizados creados por mes
    por_mes = [0] * 12
    for x in lista:
        f_ = x["fecha"] if hasattr(x["fecha"], "year") else None
        if f_ and f_.year == hoy.year and x["clave"] in ("activo", "finalizado"):
            por_mes[f_.month - 1] += 1
    prox = [x for x in lista if hasattr(x["fin"], "year") and hoy <= x["fin"] <= hoy.replace(year=hoy.year + 1)][:10]
    return _pagina(request, "contratos_resumen.html", pest=pest, cuenta=cuenta, por_mes=por_mes, anio=hoy.year, total=len(lista), prox=prox)


def _tabla_anuncios():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_anuncios (id INT AUTO_INCREMENT PRIMARY KEY, cliente INT NOT NULL DEFAULT 0, "
                       "router INT NOT NULL DEFAULT 0, plantilla INT NOT NULL DEFAULT 0, tipo VARCHAR(10) NOT NULL DEFAULT 'cliente', "
                       "fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"))


@r.get("/anuncios")
def anuncios(request: Request):
    _tabla_anuncios()
    lista = filas("SELECT a.id, u.nombre cliente, a.fecha, sv.nodo router, a.tipo, f.asuntofactura plantilla FROM iw_anuncios a "
                  "LEFT JOIN usuarios u ON u.id=a.cliente LEFT JOIN server sv ON sv.id=a.router LEFT JOIN formatos f ON f.id=a.plantilla "
                  "ORDER BY a.id DESC")
    for x in lista:
        x["tipo"] = "MASIVO" if x["tipo"] == "masivo" else "CLIENTE"
    return _pagina(request, "lista.html", titulo="Anuncios", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("cliente", "Cliente", ""), ("fecha", "Fecha", ""), ("router", "Router", ""),
                             ("tipo", "Tipo", ""), ("plantilla", "Plantilla", "")],
                   url_nuevo="/anuncios/nuevo", modal_tam="lg", url_eliminar="/anuncios/{id}/eliminar",
                   nota="El anuncio se mostrará en el navegador del cliente cuando se active la conexión con los MikroTik "
                        "(hoy queda registrado).")


@r.get("/anuncios/nuevo")
def anuncio_nuevo(request: Request):
    pls = [(str(x["id"]), x["asuntofactura"]) for x in filas("SELECT id, asuntofactura FROM formatos WHERE tipoaviso='publicidad' ORDER BY id")]
    rts = [("", "Ninguno (por cliente)")] + [(f"server_{x['id']}", x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    g = [("Nuevo Anuncio", [Campo("plantilla", "Plantilla", "select", pls, ayuda="Créalas en Ajustes > Editor plantillas > Avisos/Correos (tipo Anuncio)"),
                            Campo("grupo", "Grupo masivo", "select", rts, ayuda="Envía el anuncio a todos los clientes de un router"),
                            Campo("cliente", "Cliente (ID)", "numero", ayuda="O a un solo cliente")])]
    return _pagina(request, "form.html", titulo="Nuevo Anuncio", grupos=g, valores={}, volver="/anuncios")


@r.post("/anuncios/nuevo")
async def anuncio_guardar(request: Request):
    _tabla_anuncios()
    f = await request.form()
    grupo, cliente = f.get("grupo") or "", int(f.get("cliente") or 0)
    if not grupo and not cliente:
        return _ir("/anuncios/nuevo", error="Elige un Grupo masivo o un Cliente")
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_anuncios (cliente, router, plantilla, tipo) VALUES (:c, :r, :p, :t)"),
                  {"c": cliente, "r": int(grupo.split("_")[1]) if grupo else 0, "p": int(f.get("plantilla") or 0), "t": "masivo" if grupo else "cliente"})
    return _ir("/anuncios", ok="Anuncio registrado")


@r.post("/anuncios/{aid:int}/eliminar")
def anuncio_eliminar(aid: int):
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_anuncios WHERE id=:i"), {"i": aid})
    return _ir("/anuncios", ok="Anuncio eliminado")


# ---------------------------------------------------------------- guardado desde la ficha (pestañas)
@r.post("/clientes/{cid:int}/datos")
async def guardar_datos(request: Request, cid: int):
    form = await request.form()
    try:
        d = crud.valores_form(_campos_datos(), form)
        clave = (form.get("codigo") or "").strip()
        if clave:
            d["codigo"] = clave
        if "pasarela" in form:
            d["pasarela"] = (form.get("pasarela") or "").strip()
        ant = fila("SELECT nombre, cedula, direccion_principal FROM usuarios WHERE id=:i", i=cid) or {}
        crud.guardar("usuarios", "id", cid, d)
        z = form.get("zona")
        with engine.begin() as c:
            c.execute(text("UPDATE tblavisouser SET zona=:z WHERE cliente=:i"), {"z": z or 0, "i": cid})
        cambios = [f"{t}: {(ant.get(k) or '-')} → {(d[k] or '-')}" for k, t in (("cedula", "Nº Identificación"), ("nombre", "Cliente"), ("direccion_principal", "Dirección"))
                   if k in d and str(ant.get(k) or "").strip() != str(d[k] or "").strip()]
        crud.log(cid, _op(request), "Datos del cliente Actualizados" + (" (" + "; ".join(cambios) + ")" if cambios else ""))
        if "cedula" in d or "nombre" in d:  # el corporativo y sus próximas proformas siguen a la ficha
            from . import corporativo
            corporativo.seguir_ficha(cid, ant, d, _op(request))
    except Exception as ex:  # noqa: BLE001
        return _ir(f"/clientes/{cid}", error=str(ex))
    return _ir(f"/clientes/{cid}", ok="Datos guardados")


@r.post("/clientes/{cid:int}/cobro")
async def guardar_cobro(request: Request, cid: int):
    """Cada panel (Facturación, Facturación Electrónica, Notificaciones) guarda solo sus campos, como MikroWISP."""
    from . import phpser
    form = await request.form()
    try:
        sec = form.get("seccion") or "todo"
        selects = {"facturacion": ["tipopago", "diapago", "diafactura", "impuesto", "corteautomatico", "meses", "limit_velocidad"],
                   "electronica": ["invoice_electronic", "tipo_doc", "tipo_operacion"],
                   "notificaciones": ["tipoaviso", "avisopantalla", "tiporecordatorio", "avisosms", "avisosms2", "avisosms3"]}
        claves = selects.get(sec) or sum(selects.values(), [])
        d = {k: form.get(k) for k in claves if form.get(k) is not None}
        if sec in ("facturacion", "todo"):
            d["mora"] = "on" if form.get("mora") else ""
            d["reconexion"] = "on" if form.get("reconexion") else ""
            if "monto_mora" in form or "monto_reconexion" in form:
                from . import cargos
                actual = cargos.montos(cid)
                cargos.guardar(cid, form.get("monto_mora", actual["mora"]), form.get("monto_reconexion", actual["reconexion"]))
            for k in ("fecha_factura", "fecha_corte_fija"):
                if k in form:
                    d[k] = form.get(k) or "0000-00-00"
            if "imp1" in form:
                d["otros_impuestos"] = phpser.dumps({1: form.get("imp1") or "0", 2: form.get("imp2") or "0", 3: form.get("imp3") or "0"})
        if sec == "electronica" and form.get("auto") is not None:
            d["invoice_data"] = phpser.dumps({"auto": form.get("auto")})
        from . import trazas
        aid = valor("SELECT id FROM tblavisouser WHERE cliente=:i", i=cid)
        antes = trazas.configs("a.cliente=:c", c=cid).get(cid, {})
        crud.guardar("tblavisouser", "id", aid or 0, d if aid else crud.completar("tblavisouser", {**d, "cliente": cid}))
        trazas.registrar(cid, _op(request), "Cambio en configuración facturación y notificaciones ({{cliente}})",
                         antes, trazas.configs("a.cliente=:c", c=cid).get(cid, {}))
    except Exception as ex:  # noqa: BLE001
        return _ir(f"/clientes/{cid}?tab=facturacion&sub=configuracion", error=str(ex))
    return _ir(f"/clientes/{cid}?tab=facturacion&sub=configuracion", ok="Configuración guardada")


@r.post("/clientes/{cid:int}/notas")
async def agregar_nota(request: Request, cid: int):
    form = await request.form()
    tipo = 1 if request.query_params.get("tipo") == "1" else 0
    archivo = _guardar_archivo(cid, form.get("adjunto"))
    if tipo == 1 and not archivo:
        return _ir(f"/clientes/{cid}/documento/nuevo", error="Elige un archivo PDF")
    with engine.begin() as c:
        c.execute(text("INSERT INTO notas (idcliente, asunto, mensaje, fecha, adjuntos, idoperador, imagen, tipo, portal) "
                       "VALUES (:c, :a, :m, NOW(), :adj, :o, '', :t, :p)"),
                  {"c": cid, "a": (form.get("asunto") or "")[:150], "m": form.get("mensaje") or "", "adj": archivo[:300],
                   "o": _op(request), "t": tipo, "p": "on" if form.get("portal") else ""})
    crud.log(cid, _op(request), "Documento agregado" if tipo else "Nota agregada")
    return _ir(f"/clientes/{cid}?tab=documentos", ok="Documento guardado" if tipo else "Nota agregada")


def campos_cobro_ficha():
    return [c for c in _campos_cobro() if c.nombre not in ("zona", "tipo_estrato")]


def opciones_cobro():
    """Listas de la pestaña Facturación > Configuración (mismos valores que MikroWISP) y plantillas de configuración."""
    from . import phpser
    plant = []
    for x in filas("SELECT id, nombre, data FROM predeterminado ORDER BY id"):
        try:
            cfg = (phpser.loads(x["data"]) or {}).get("config", {})
        except Exception:  # noqa: BLE001
            cfg = {}
        plant.append({"id": int(x["id"]), "nombre": x["nombre"], "config": {k: str(v) for k, v in cfg.items()}})
    return {"tipopago": [("0", "Prepago (Adelantado)"), ("1", "Postpago (Vencido)")],
            "diapago": [(str(i), f"{i:02d}") for i in range(1, 29)], "diafactura": DIAS_ANTES, "impuesto": IMPUESTO,
            "corteautomatico": GRACIA, "meses": MESES_CORTE, "limit_velocidad": [("0", "Desactivado"), ("1", "Activar")],
            "invoice_electronic": [("0", "Desactivado"), ("1", "Activado")],
            "tipo_doc": [("0", "DNI"), ("1", "RUC"), ("2", "PASAPORTE"), ("3", "CARNET EXTRANJERIA")],
            "tipo_operacion": [("0", "GRAVADA"), ("1", "GRATUITA")],
            "auto": [("0", "Desactivado"), ("1", "Al Crear factura de servicio"), ("2", "Al Registrar pago")],
            "tipoaviso": AVISOS, "avisopantalla": DIAS_ANTES, "tiporecordatorio": AVISOS, "avisosms": RECORDATORIO,
            "plantillas": plant}


@r.post("/clientes/masivo")
async def masivo(request: Request):
    form = await request.form()
    ids = [int(x) for x in form.getlist("ids")]
    if form.get("accion") == "eliminar" and ids:
        for cid in ids:
            nombre = valor("SELECT nombre FROM usuarios WHERE id=:i", i=cid)
            _borrar_cliente(cid, False)
            crud.log(0, _op(request), f"Cliente eliminado ({nombre}) #{cid} (masivo)")
        return _ir("/clientes", ok=f"{len(ids)} usuario(s) eliminado(s)")
    nuevo = {"suspender": "SUSPENDIDO", "activar": "ACTIVO"}.get(form.get("accion", ""))
    if not ids or not nuevo:
        return _ir("/clientes", error="Nada seleccionado")
    for cid in ids:
        with engine.begin() as c:
            c.execute(text("UPDATE usuarios SET estado=:e WHERE id=:i AND estado<>'RETIRADO'"), {"e": nuevo, "i": cid})
            if nuevo == "SUSPENDIDO":
                c.execute(text("UPDATE tblavisouser SET fecha_suspendido=NOW() WHERE cliente=:i"), {"i": cid})
        from . import provision
        __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)
        mk_txt = provision.seguro(provision.estado_cliente, cid, nuevo == "SUSPENDIDO")
        from .recojo import barrido_fondo; barrido_fondo()  # noqa: E702
        crud.log(cid, _op(request), ("Servicio Suspendido" if nuevo == "SUSPENDIDO" else "Servicio Activado") +
                 (f" (masivo) | {mk_txt}" if mk_txt else " (masivo, pendiente de aplicar en el MikroTik)"))
    return _ir(crud.volver_ref(request, "/clientes"), ok=f"{len(ids)} usuario(s) {nuevo.lower()}(s). El detalle del MikroTik queda en el log de cada cliente.")


def _borrar_cliente(cid: int, todo: bool):
    from . import provision
    for x in filas("SELECT id FROM tblservicios WHERE idcliente=:i", i=cid):
        provision.seguro(provision.baja, int(x["id"]))
    with engine.begin() as c:
        c.execute(text("DELETE FROM tblservicios WHERE idcliente=:i"), {"i": cid})
        c.execute(text("DELETE FROM tblavisouser WHERE cliente=:i"), {"i": cid})
        c.execute(text("DELETE FROM usuarios WHERE id=:i"), {"i": cid})
        if todo:  # "Eliminar todos los datos": también facturas, pagos, tickets, notas y mensajes
            c.execute(text("DELETE fi FROM facturaitems fi JOIN facturas f ON f.id=fi.idfactura WHERE f.idcliente=:i"), {"i": cid})
            for sql in ("DELETE FROM facturas WHERE idcliente=:i", "DELETE FROM operaciones WHERE idcliente=:i",
                        "DELETE t FROM ticket t JOIN soporte s ON s.id=t.idticket WHERE s.idcliente=:i",
                        "DELETE FROM soporte WHERE idcliente=:i", "DELETE FROM notas WHERE idcliente=:i",
                        "DELETE FROM smsmensajes WHERE user=:i", "DELETE FROM mail WHERE userid=:i", "DELETE FROM saldos WHERE iduser=:i"):
                c.execute(text(sql), {"i": cid})


@r.post("/clientes/{cid:int}/eliminar")
async def eliminar_cliente(request: Request, cid: int):
    form = await request.form()
    nombre = valor("SELECT nombre FROM usuarios WHERE id=:i", i=cid)
    _borrar_cliente(cid, bool(form.get("todo")))
    crud.log(0, _op(request), f"Cliente eliminado ({nombre}) #{cid}" + (" con todos sus datos" if form.get("todo") else ""))
    return _ir("/clientes", ok=f"Cliente {nombre} eliminado")


# ---------------------------------------------------------------- Email & SMS (se guardan como PENDIENTE: aún no se envían)
def _contexto_cliente(cid: int) -> dict:
    from .plantillas import datos_factura
    f = fila("SELECT id FROM facturas WHERE idcliente=:c ORDER BY id DESC LIMIT 1", c=cid)
    if f:
        return datos_factura(int(f["id"]))
    u = fila("SELECT * FROM usuarios WHERE id=:i", i=cid) or {}
    return {"nombre_cliente": u.get("nombre", ""), "id_cliente": cid, "codigo_cliente": cid, "cedula_cliente": u.get("cedula", "")}


@r.get("/plantillas/{pid:int}/cliente/{cid:int}")
def plantilla_cliente(pid: int, cid: int):
    from fastapi.responses import JSONResponse
    from .plantillas import render
    p = fila("SELECT html, asuntofactura FROM formatos WHERE id=:i", i=pid) or {"html": "", "asuntofactura": ""}
    ctx = _contexto_cliente(cid)
    return JSONResponse({"html": render(p["html"] or "", ctx), "asunto": render(p["asuntofactura"] or "", ctx)})


def _canales_uno(cid: int) -> tuple[dict, list]:
    """Datos del cliente y canales para un mensaje individual: [(clave, texto, listo)]."""
    from . import notificar as nt
    from . import sms
    u = fila("SELECT u.nombre, u.movil, a.id_telegram FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE u.id=:i", i=cid) or {}
    w, tg = nt.conf(nt.WA_CLAVES), nt.conf(nt.TG_CLAVES)
    u["chat"] = str(int(u.get("id_telegram") or 0) or "")
    out = [("sms", "SMS", bool(sms._gateway())), ("wa", "WhatsApp", w["wa_activo"] == "on" and bool(w["wa_url"] and w["wa_token"] and w["wa_inbox"]))]
    if u["chat"]:
        out.append(("telegram", "Telegram", tg["tgc_activo"] == "on" and bool(tg["tgc_token"])))
    return u, out


@r.get("/clientes/{cid:int}/sms/nuevo")
def sms_form(request: Request, cid: int):
    """Mensaje individual: se elige SMS, WhatsApp o Telegram y sale en el momento (Julio 21/12)."""
    from . import sms
    u, canales = _canales_uno(cid)
    num = sms._numero(u.get("movil") or "")
    destino = num if len(num) == 9 else "sin celular válido en la ficha"
    ops = [(k, t if ok else f"{t} (sin configurar)") for k, t, ok in canales]
    g = [("", [Campo("canal", "Enviar por", "select", ops, requerido=True),
               Campo("mensaje", f"Mensaje a enviar ({destino})", "area", requerido=True)])]
    js = ("const t=document.querySelector('[name=mensaje]'),k=document.querySelector('[name=canal]');t.style.height='120px';const c=document.createElement('div');"
          "c.style.cssText='text-align:center;font-size:12px;margin-top:4px';t.after(c);const n=document.createElement('div');n.style.cssText='font-size:12px;color:#707478;margin-top:6px';c.after(n);"
          "const p=()=>{const m=k.value=='sms'?160:1000;t.maxLength=m;if(t.value.length>m)t.value=t.value.slice(0,m);c.innerHTML='Caracteres <b>'+t.value.length+'/'+m+'</b>';"
          "n.textContent=k.value=='wa'?'WhatsApp solo entrega este texto si el cliente escribió en las últimas 24 horas.':''};"
          "t.addEventListener('input',p);k.addEventListener('change',p);p()")
    return _pagina(request, "form.html", titulo="Nuevo mensaje", grupos=g, valores={"canal": next((k for k, _, ok in canales if ok), "sms")}, apilado=True,
                   sin_cerrar=True, boton_borde=True, boton="Enviar mensaje", accion=f"/clientes/{cid}/sms", extra_js=js)


@r.get("/clientes/{cid:int}/correo/nuevo")
def correo_cliente_form(request: Request, cid: int, plantilla: str = ""):
    """Nuevo correo al cliente (ventana grande como MikroWISP): De, Para, Asunto, Plantilla y editor."""
    u = fila("SELECT correo FROM usuarios WHERE id=:i", i=cid) or {}
    conf = {x["setting"]: x["value"] for x in filas("SELECT setting, value FROM tblconfiguration WHERE setting IN ('correo_factura','correo_soporte','correo_sistema')")}
    de = [(conf.get(k) or "", f"{n} ({conf.get(k) or ''})") for k, n in (("correo_factura", "Facturación"), ("correo_soporte", "Soporte"), ("correo_sistema", "Sistema")) if conf.get(k)]
    para = [(e.strip(), e.strip()) for e in (u.get("correo") or "").split(",") if "@" in e] or [("", "no hay correo")]
    pls = filas("SELECT id, tipoaviso, asuntofactura FROM formatos WHERE tipoaviso IN ('email','newuser','factura','pago','avisopago','corte') ORDER BY id")
    sel = next((str(p["id"]) for p in pls if plantilla and p["tipoaviso"] == plantilla), "")
    g = [("", [Campo("remitente", "De", "select", de or [("", "no hay correo")], requerido=True),
               Campo("destino", "Para", "select", para, requerido=True), Campo("asunto", "Asunto", requerido=True),
               Campo("plantilla", "Plantilla", "select", [("", "Seleccionar plantilla")] + [(str(p["id"]), p["asuntofactura"] or p["tipoaviso"]) for p in pls]),
               Campo("cuerpo", "", "editor", ayuda="300")])]
    js = (f"const ps=document.querySelector('[name=plantilla]');async function cargar(){{if(!ps.value)return;const j=await (await fetch('/plantillas/'+ps.value+'/cliente/{cid}')).json();"
          "const t=document.querySelector('[name=cuerpo]');if(t._ed)t._ed.value=j.html;else t.value=j.html;document.querySelector('[name=asunto]').value=j.asunto}"
          "ps.addEventListener('change',cargar);if(ps.value)setTimeout(cargar,300)")
    return _pagina(request, "form.html", titulo="Nuevo correo", grupos=g, valores={"plantilla": sel}, sin_cerrar=True, boton_borde=True,
                   boton="Enviar correo", accion=f"/clientes/{cid}/correo", extra_js=js)


@r.post("/clientes/{cid:int}/sms")
async def nuevo_sms(request: Request, cid: int):
    from starlette.concurrency import run_in_threadpool
    from . import sms
    form = await request.form()
    volver = f"/clientes/{cid}?tab=mensajes"
    msj, canal = (form.get("mensaje") or "").strip(), form.get("canal") or "sms"
    u, canales = _canales_uno(cid)
    listo = {k: ok for k, _, ok in canales}
    if canal not in listo:
        return _ir(volver, error="Elige por dónde enviar el mensaje")
    nom = sms.CANALES[canal][0]
    if not msj:
        return _ir(volver, error="Escribe el mensaje")
    if not listo[canal]:
        return _ir(volver, error=f"{nom} no está configurado (Ajustes › Mensajeria): no se envió nada")
    destino = u["chat"] if canal == "telegram" else sms._numero(u.get("movil") or "")
    if canal != "telegram" and len(destino) != 9:
        return _ir(volver, error="El cliente no tiene un celular válido en su ficha: no se envió nada")
    ok, det = await run_in_threadpool(sms.enviar_uno, cid, destino, msj[:160] if canal == "sms" else msj, canal, u.get("nombre") or "")
    crud.log(cid, _op(request), f"{nom} individual a {destino}: {'enviado' if ok else 'error'}")
    return _ir(volver, **({"ok": f"{nom} enviado a {destino}"} if ok else {"error": f"El {nom} no salió: {det[:200]}"}))


@r.post("/clientes/{cid:int}/correo")
async def nuevo_correo(request: Request, cid: int):
    form = await request.form()
    destino = form.get("destino") or (valor("SELECT correo FROM usuarios WHERE id=:i", i=cid) or "").split(",")[0].strip()
    remitente = form.get("remitente") or valor("SELECT value FROM tblconfiguration WHERE setting='correo_factura'") or ""
    with engine.begin() as c:
        c.execute(text("INSERT INTO mail (userid, asunto, cuerpo, adjunto, enviado, estado, mailremitente, maildestino, log, pdfpayu, facturaid) "
                       "VALUES (:u, :a, :b, '', NOW(), 'pendiente', :r, :d, 'En cola', '', 0)"),
                  {"u": cid, "a": (form.get("asunto") or "")[:250], "b": form.get("cuerpo") or "", "r": remitente, "d": destino})
    crud.log(cid, _op(request), f"Correo registrado (pendiente de envío) a {destino}")
    return _ir(f"/clientes/{cid}?tab=mensajes", ok="Correo en cola: sale en menos de un minuto" if _envio_on() else "Correo guardado como PENDIENTE (el envío de correos está apagado en Ajustes)")


# ---------------------------------------------------------------- Servicios Voip y Productos recurrentes (como MikroWISP)
def _campos_voip():
    planes = [(str(x["id"]), x["plan"]) for x in filas("SELECT id, plan FROM perfilesvoip ORDER BY plan")]
    return [Campo("idperfil", "Plan", "select", planes or [("0", "Sin planes de voz (crea uno en Servicios > Voz)")]),
            Campo("costo", "Costo", "numero"), Campo("server", "Primary SIP Server"), Campo("sipuser", "SIP User ID"),
            Campo("sipid", "Authenticate ID"), Campo("contrasena", "Contraseña"), Campo("codigoverificacion", "Código de verificación"),
            Campo("numerotelefono", "Número Telefono"), Campo("instalacion", "Fecha Instalación", "fecha"),
            Campo("descripcion", "Descripción", "area", nota="(Texto para factura.)"), Campo("notas", "Notas", "area")]


@r.get("/clientes/{cid:int}/voip/nuevo")
@r.get("/clientes/{cid:int}/voip/{vid:int}")
def voip_form(request: Request, cid: int, vid: int = 0):
    v = fila("SELECT * FROM tblserviciosvoip WHERE id=:i AND cliente=:c", i=vid, c=cid) if vid else {"instalacion": date.today().isoformat()}
    return _pagina(request, "form.html", titulo="Editar servicio Voip" if vid else "Nuevo servicio Voip", valores=dict(v or {}),
                   grupos=[("", _campos_voip())], volver=f"/clientes/{cid}?tab=servicios")


@r.post("/clientes/{cid:int}/voip/nuevo")
@r.post("/clientes/{cid:int}/voip/{vid:int}")
async def voip_guardar(request: Request, cid: int, vid: int = 0):
    try:
        d = crud.valores_form(_campos_voip(), await request.form())
        if not vid:
            if not d.get("costo") or d["costo"] == "0":
                d["costo"] = valor("SELECT costo FROM perfilesvoip WHERE id=:i", i=d["idperfil"]) or 0
            d = crud.completar("tblserviciosvoip", {**d, "cliente": cid})
        crud.guardar("tblserviciosvoip", "id", vid, d)
        crud.log(cid, _op(request), "Servicio Voip " + ("editado" if vid else "agregado"))
    except Exception as e:  # noqa: BLE001
        return _ir(f"/clientes/{cid}/voip/{vid or 'nuevo'}", error=str(e))
    return _ir(f"/clientes/{cid}?tab=servicios", ok="Servicio Voip guardado")


@r.post("/clientes/{cid:int}/voip/{vid:int}/eliminar")
def voip_eliminar(request: Request, cid: int, vid: int):
    with engine.begin() as c:
        c.execute(text("DELETE FROM tblserviciosvoip WHERE id=:i AND cliente=:c"), {"i": vid, "c": cid})
    crud.log(cid, _op(request), "Servicio Voip eliminado")
    return _ir(f"/clientes/{cid}?tab=servicios", ok="Servicio Voip eliminado")


TIPOS_PAGO = [("1", "Un solo pago"), ("0", "Mensualmente")] + [(str(n), f"Pago en {n} Cuotas") for n in range(2, 13)]


@r.get("/clientes/{cid:int}/recurrente/nuevo")
def recurrente_form(request: Request, cid: int):
    prods = filas("SELECT p.id, p.producto, p.costo, p.tipo, COALESCE(c.categoria, IF(p.tipo='otro', p.producto, p.tipo)) cat "
                  "FROM productos p LEFT JOIN categorias c ON c.id=p.catid WHERE p.tipo IN ('producto','otro') ORDER BY cat, p.producto") \
        if valor("SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='productos' AND column_name='catid'") \
        else filas("SELECT id, producto, costo, tipo, producto cat FROM productos WHERE tipo IN ('producto','otro') ORDER BY producto")
    cats = sorted({p["cat"] for p in prods})
    ops = "".join(f'<option value="{p["id"]}" data-cat="{p["cat"]}" data-costo="{p["costo"]}">{p["producto"]}</option>' for p in prods)
    extra = ("<script>const S=document.querySelector('[name=cat]'),P=document.querySelector('[name=productoid]'),M=document.querySelector('[name=monto]');"
             f"P.innerHTML={ops!r};function f(){{[...P.options].forEach(o=>o.hidden=S.value&&o.dataset.cat!==S.value);const v=[...P.options].find(o=>!o.hidden);if(v){{P.value=v.value;M.value=v.dataset.costo}}}}"
             "S.onchange=f;P.onchange=()=>{M.value=P.selectedOptions[0].dataset.costo};f();</script>")
    g = [("", [Campo("cat", "Categoria producto", "select", [("", "")] + [(c, c) for c in cats]),
               Campo("productoid", "Producto", "select", []), Campo("totalcuota", "Tipo de pago", "select", TIPOS_PAGO),
               Campo("monto", "Monto", "numero")])]
    return _pagina(request, "form.html", titulo="Agregar Servicios Recurrentes", grupos=g, valores={}, extra=extra,
                   boton="Registrar", volver=f"/clientes/{cid}?tab=servicios")


@r.post("/clientes/{cid:int}/recurrente/nuevo")
async def recurrente_guardar(request: Request, cid: int):
    f = await request.form()
    try:
        tc = int(f.get("totalcuota") or 1)
        d = crud.completar("alquileres", {"userid": cid, "fechaingreso": date.today().isoformat(), "fechaproxima": date.today().isoformat(),
                                          "productoid": int(f.get("productoid") or 0), "ciclo": 0, "tipoa": "mensual" if tc == 0 else "cuotas",
                                          "totalcuota": tc, "ncuota": 0, "monto": f.get("monto") or 0, "state": "activo", "idinstall": 0})
        if not d["productoid"]:
            raise ValueError("Elige un producto")
        crud.guardar("alquileres", "id", 0, d)
        crud.log(cid, _op(request), "Producto/servicio recurrente agregado")
    except Exception as e:  # noqa: BLE001
        return _ir(f"/clientes/{cid}/recurrente/nuevo", error=str(e))
    return _ir(f"/clientes/{cid}?tab=servicios", ok="Agregado. Se cobrará en el ciclo de facturación.")


@r.post("/clientes/{cid:int}/recurrente/{aid:int}/eliminar")
def recurrente_eliminar(request: Request, cid: int, aid: int):
    with engine.begin() as c:
        c.execute(text("DELETE FROM alquileres WHERE id=:i AND userid=:c"), {"i": aid, "c": cid})
    crud.log(cid, _op(request), "Producto/servicio recurrente eliminado")
    return _ir(f"/clientes/{cid}?tab=servicios", ok="Eliminado")


# ---------------------------------------------------------------- Enviar comprobante (icono "compartir" de la factura)
@r.post("/facturas/{fid:int}/enviar")
async def factura_enviar(request: Request, fid: int):
    """Confirmación de pago por correo (Recibo o Factura), o emitir la boleta SUNAT (en simulación)."""
    from .plantillas import datos_factura, render
    form = await request.form()
    tipo = form.get("tipo") or "recibo"
    f = fila("SELECT id, idcliente, total FROM facturas WHERE id=:i", i=fid)
    if not f:
        return JSONResponse({"estado": "error", "salida": "Factura no encontrada"})
    cid = int(f["idcliente"])
    if tipo == "sunat" and float(f["total"] or 0) <= 0:  # las de S/ 0.00 (autopagadas) nunca van a SUNAT, como en MikroWISP
        return JSONResponse({"estado": "ok", "salida": "Esta factura es de S/ 0.00 (autopagada): no lleva comprobante SUNAT."})
    if tipo == "sunat":
        from . import sunat
        if sunat.ajustes()["sunat_envio"] == "activo" and sunat.ya_emitido(fid):
            from .main import _cpe_de
            c_ = _cpe_de(fid) or {}
            return JSONResponse({"estado": "ok", "salida": f"Esta factura ya tiene su comprobante {c_.get('numero', '')}: no se emite otro."})
        try:
            r = sunat.enviar(fid)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"estado": "error", "salida": str(e)})
        crud.log(cid, _op(request), f"Comprobante SUNAT de la factura {fid} ({r['estado']})")
        if r["estado"] == "simulacion":
            return JSONResponse({"estado": "ok", "salida": "Comprobante armado en modo simulación (no se envió a SUNAT)."})
        p_ = (r.get("respuesta") or {})
        return JSONResponse({"estado": "ok", "salida": f"Comprobante {p_.get('serie', '')}-{p_.get('numero', '')} enviado a SUNAT"})
    from .diseno import correo_html
    asunto, cuerpo = correo_html(fid, "pago")
    if tipo == "factura":  # el asunto decía «Recibo» también en la confirmación con formato Factura
        asunto = asunto.replace("Recibo N°", "Factura N°")
    destino = valor("SELECT correo FROM usuarios WHERE id=:i", i=cid) or ""
    if not destino:
        return JSONResponse({"estado": "error", "salida": "El cliente no tiene correo registrado"})
    remitente = valor("SELECT value FROM tblconfiguration WHERE setting='correo_factura'") or ""
    with engine.begin() as c:
        c.execute(text("INSERT INTO mail (userid, asunto, cuerpo, adjunto, enviado, estado, mailremitente, maildestino, log, pdfpayu, facturaid) "
                       "VALUES (:u, :a, :b, :adj, NOW(), 'pendiente', :r, :d, 'En cola', '', :f)"),
                  {"u": cid, "a": asunto[:250], "b": cuerpo, "adj": tipo, "r": remitente, "d": destino, "f": fid})
    crud.log(cid, _op(request), f"Confirmación de pago ({tipo}) de la factura {fid} registrada para {destino}")
    from .envio_correo import activo as _env_on
    return JSONResponse({"estado": "ok", "salida": (f"Correo con el {tipo} en cola: sale en menos de un minuto a {destino}" if _env_on() else f"Correo con el {tipo} guardado como PENDIENTE para {destino} (el envío de correos está apagado)")})


# ---------------------------------------------------------------- Saldos (Facturación > Saldos > Agregar saldo)
@r.get("/clientes/{cid:int}/saldo/nuevo")
def saldo_form(request: Request, cid: int):
    g = [("", [Campo("monto", "Monto", "numero", requerido=True, prefijo="S/."),
               Campo("descripcion", "Descripción", "area", ayuda="NOTA: Recuerde que el saldo agregado será aplicado en la próxima factura servicio que sea creado.")])]
    return _pagina(request, "form.html", titulo="Saldo cliente", grupos=g, valores={}, boton="Registrar saldo", apilado=True, nota_plana=True, sin_cerrar=True, boton_borde=True,
                   nota="Aquí puede agregar saldos a la cuenta del cliente ya sea un saldo a favor o descuento (Ejm: -100) o un saldo en contra (Ejm: 100)",
                   volver=f"/clientes/{cid}?tab=facturacion&sub=saldos")


@r.post("/clientes/{cid:int}/saldo/nuevo")
async def saldo_guardar(request: Request, cid: int):
    f = await request.form()
    try:
        monto = float(f.get("monto") or 0)
        if not monto:
            raise ValueError("Indica el monto")
        with engine.begin() as c:
            c.execute(text("INSERT INTO saldos (iduser, idorigen, iddestino, estado, monto, fecha, descripcion, codigopasarela, moneda) "
                           "VALUES (:u, 0, 0, 'no cobrado', :m, CURDATE(), :d, '', 1)"),
                      {"u": cid, "m": monto, "d": (f.get("descripcion") or "")[:250]})
        crud.log(cid, _op(request), f"Saldo agregado: {monto:.2f}")
    except Exception as e:  # noqa: BLE001
        return _ir(f"/clientes/{cid}/saldo/nuevo", error=str(e))
    return _ir(f"/clientes/{cid}?tab=facturacion&sub=saldos", ok="Saldo registrado")


@r.post("/clientes/{cid:int}/saldo/{sid:int}/eliminar")
def saldo_eliminar(request: Request, cid: int, sid: int):
    with engine.begin() as c:
        c.execute(text("DELETE FROM saldos WHERE id=:i AND iduser=:u AND estado='no cobrado'"), {"i": sid, "u": cid})
    crud.log(cid, _op(request), "Saldo eliminado")
    return _ir(f"/clientes/{cid}?tab=facturacion&sub=saldos", ok="Saldo eliminado")


# ---------------------------------------------------------------- Documentos: contratos, PDF y notas (como MikroWISP)
import os as _os  # noqa: E402

ARCHIVOS = "/archivos"


def _guardar_archivo(cid: int, up) -> str:
    """Guarda un archivo subido en /archivos/clientes/<cid>/ y devuelve su nombre."""
    if not up or not getattr(up, "filename", ""):
        return ""
    nombre = "".join(ch for ch in _os.path.basename(up.filename) if ch.isalnum() or ch in "._- ")[:120] or "archivo"
    carpeta = _os.path.join(ARCHIVOS, "clientes", str(cid))
    _os.makedirs(carpeta, exist_ok=True)
    base, ext = _os.path.splitext(nombre)
    destino, n = _os.path.join(carpeta, nombre), 1
    while _os.path.exists(destino):
        nombre = f"{base}-{n}{ext}"
        destino, n = _os.path.join(carpeta, nombre), n + 1
    with open(destino, "wb") as f:
        f.write(up.file.read())
    return nombre


@r.get("/clientes/{cid:int}/archivo/{nid:int}")
def ver_archivo(cid: int, nid: int):
    from fastapi.responses import FileResponse
    n = fila("SELECT adjuntos FROM notas WHERE id=:i AND idcliente=:c", i=nid, c=cid)
    ruta = _os.path.join(ARCHIVOS, "clientes", str(cid), (n or {}).get("adjuntos") or "")
    if not n or not n["adjuntos"] or not _os.path.isfile(ruta):
        return _ir(f"/clientes/{cid}?tab=documentos", error="El archivo no está en Inventa ISP (los adjuntos antiguos quedaron en el servidor anterior)")
    return FileResponse(ruta, filename=n["adjuntos"])


@r.get("/clientes/{cid:int}/nota/nueva")
def nota_form(request: Request, cid: int):
    g = [("", [Campo("asunto", "Título Nota", requerido=True), Campo("adjunto", "Archivo Adjunto", "archivo"),
               Campo("mensaje", "Nota", "area", requerido=True)])]
    return _pagina(request, "form.html", titulo="Nueva Nota", grupos=g, valores={}, boton="Registrar",
                   accion=f"/clientes/{cid}/notas", volver=f"/clientes/{cid}?tab=documentos")


@r.get("/clientes/{cid:int}/documento/nuevo")
def documento_form(request: Request, cid: int):
    g = [("", [Campo("adjunto", "Archivo (.PDF)", "archivo", requerido=True, placeholder="application/pdf"),
               Campo("asunto", "Título", requerido=True), Campo("mensaje", "Descripción", "area"),
               Campo("portal", "Mostrar al cliente", "switch")])]
    return _pagina(request, "form.html", titulo="Nuevo documento", grupos=g, valores={}, boton="Guardar",
                   accion=f"/clientes/{cid}/notas?tipo=1", volver=f"/clientes/{cid}?tab=documentos")


@r.post("/clientes/{cid:int}/notas/{nid:int}/eliminar")
def nota_eliminar(request: Request, cid: int, nid: int):
    n = fila("SELECT adjuntos, tipo FROM notas WHERE id=:i AND idcliente=:c", i=nid, c=cid)
    if n:
        with engine.begin() as c:
            c.execute(text("DELETE FROM notas WHERE id=:i"), {"i": nid})
        ruta = _os.path.join(ARCHIVOS, "clientes", str(cid), n["adjuntos"] or "")
        if n["adjuntos"] and _os.path.isfile(ruta):
            _os.remove(ruta)
        crud.log(cid, _op(request), ("Documento" if int(n["tipo"] or 0) == 1 else "Nota") + " eliminado(a)")
    return _ir(f"/clientes/{cid}?tab=documentos", ok="Eliminado")


ESTADOS_CONTRATO = [("0", "Esperar Aprobación del cliente"), ("1", "Activo"), ("2", "Anulado"), ("3", "Finalizado")]


def _contrato_items(cid: int) -> dict:
    """Servicios, servicios personalizados y productos (comodato) del cliente para elegir en el contrato, como MikroWISP."""
    srv = filas("SELECT s.id, COALESCE(p.plan, s.descripcion) plan, s.costo, REPLACE(SUBSTRING_INDEX(p.velocidad,'/',1),'K','') subida, "
                "REPLACE(SUBSTRING_INDEX(p.velocidad,'/',-1),'K','') bajada FROM tblservicios s "
                "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:c AND s.tiposervicio='internet' ORDER BY s.id", c=cid)
    otros = filas("SELECT s.id, COALESCE(NULLIF(s.descripcion,''), pr.producto) nombre, s.costo FROM tblservicios s "
                  "LEFT JOIN productos pr ON pr.id=s.idperfil WHERE s.idcliente=:c AND s.tiposervicio='otro' ORDER BY s.id", c=cid)
    prods = filas("SELECT a.id, pr.producto equipo, a.serial_producto serial, a.mac_producto mac, a.costo precio, a.estado detalle "
                  "FROM almacen a LEFT JOIN productos pr ON pr.id=a.productoid WHERE a.userid=:c ORDER BY a.id", c=cid)
    return {"srv": srv, "otros": otros, "prods": prods}


def _acordeon_contrato(it: dict) -> str:
    e = html.escape

    def tabla(cab, filas_):
        return ('<table class="t no-dt ct-t"><tr><th></th>' + "".join(f"<th>{c}</th>" for c in cab) + "</tr>" + "".join(filas_) + "</table>")
    srv = [f'<tr><td><input type="checkbox" name="srv" value="{x["id"]}"></td><td><input class="f" name="srv_plan_{x["id"]}" value="{e(str(x["plan"] or ""))}"></td>'
           f'<td><input class="f" name="srv_costo_{x["id"]}" value="S/. {float(x["costo"] or 0):.2f}"></td>'
           f'<td><input class="f" name="srv_sub_{x["id"]}" value="{e(str(x["subida"] or ""))}Kbps"></td><td><input class="f" name="srv_baj_{x["id"]}" value="{e(str(x["bajada"] or ""))}Kbps"></td></tr>'
           for x in it["srv"]]
    otr = [f'<tr><td><input type="checkbox" name="otr" value="{x["id"]}"></td><td><input class="f" name="otr_nom_{x["id"]}" value="{e(str(x["nombre"] or ""))}"></td>'
           f'<td><input class="f" name="otr_costo_{x["id"]}" value="S/. {float(x["costo"] or 0):.2f}"></td></tr>' for x in it["otros"]]
    pro = [f'<tr><td><input type="checkbox" name="pro" value="{x["id"]}"></td>' + "".join(
           f'<td><input class="f" name="pro_{k}_{x["id"]}" value="{e(str(v))}"></td>' for k, v in
           (("equipo", x["equipo"] or ""), ("serial", x["serial"] or ""), ("mac", x["mac"] or ""), ("precio", f"S/. {float(x['precio'] or 0):.2f}"), ("detalle", x["detalle"] or "")))
           + "</tr>" for x in it["prods"]]
    sec = [("Seleccionar Servicios", tabla(["Nombre", "Costo", "Subida", "Bajada"], srv)),
           ("Servicios personalizado", tabla(["Nombre", "Costo"], otr)),
           ("Seleccionar Productos", tabla(["Equipo", "Serial", "Mac Address", "Precio", "Detalle"], pro))]
    h = "".join(f'<div class="ct-sec"><div class="ct-cab" onclick="ctAbrir(this)">{t} <small>(Opcional)</small></div><div class="ct-cu">{tb}</div></div>' for t, tb in sec)
    return ('<div class="ct-acc">' + h + '</div><style>.ct-acc{margin:4px 0 16px}.ct-cab{background:#000;color:#fff;padding:14px 15px;font-size:13px;cursor:pointer;'
            'margin-top:2px;border-radius:3px 3px 0 0}.ct-cab small{font-size:10px}.ct-cu{display:none;border:1px solid #dee2e6;padding:14px 16px}'
            '.ct-sec.on .ct-cu{display:block}.ct-t{width:100%}.ct-t th{text-align:center;font-weight:700;background:none;border-bottom:1px solid #dee2e6}'
            '.ct-t td{padding:4px}.ct-t .f{width:100%;height:30px}</style>'
            '<script>function ctAbrir(c){const s=c.parentElement,on=s.classList.contains("on");document.querySelectorAll(".ct-sec").forEach(x=>x.classList.remove("on"));if(!on)s.classList.add("on")}</script>')


@r.get("/clientes/{cid:int}/contrato/nuevo")
def contrato_form(request: Request, cid: int):
    from . import contrato_inventa
    pid_inventa = contrato_inventa.asegurar_plantilla()
    plantillas_ = [(str(x["id"]), x["asuntofactura"] or "CONTRATO") for x in filas("SELECT id, asuntofactura FROM formatos WHERE tipoaviso='contrato' ORDER BY id")]
    g = [("", [Campo("titulo", "Título", requerido=True, placeholder=f"Contrato {date.today().year}"),
               Campo("numero_externo", "Nº Externo", nota="Al completar este campo el Nº de contrato interno será reemplazado por este número en la plantilla."),
               Campo("inicio", "Fecha Inicio", "fecha", requerido=True),
               Campo("meses", "Duración", "select", [("0", "Indefinido")] + [(str(i), f"{i} Meses") for i in range(2, 61)]),
               Campo("plantilla", "Plantilla", "select", plantillas_ or [("0", "Sin plantilla de contrato")]),
               Campo("estado", "Estado", "select", ESTADOS_CONTRATO)]),
         ("", [Campo("portal", "Mostrar al cliente", "switch"), Campo("logo_contrato", "Mostrar Logo", "switch")])]
    js = "const fi=document.querySelector('[name=inicio]');if(fi)fi.style.maxWidth='160px'"
    return _pagina(request, "form.html", titulo="Nuevo Contrato", grupos=g, valores={"inicio": date.today().isoformat(), "meses": "12", "plantilla": str(pid_inventa)},
                   boton="Generar contrato", volver=f"/clientes/{cid}?tab=documentos", entre_html=_acordeon_contrato(_contrato_items(cid)),
                   extra_js=js)


@r.post("/clientes/{cid:int}/contrato/nuevo")
async def contrato_guardar(request: Request, cid: int):
    from .plantillas import render
    f = await request.form()
    try:
        inicio = date.fromisoformat(f.get("inicio") or date.today().isoformat())
        meses = int(f.get("meses") or 0)
        fin = "0000-00-00"
        fin_d = None
        if meses:
            y, m = divmod(inicio.month - 1 + meses, 12)
            fin_d = inicio.replace(year=inicio.year + y, month=m + 1, day=min(inicio.day, 28))
            fin = fin_d.isoformat()
        p = fila("SELECT html FROM formatos WHERE id=:i", i=int(f.get("plantilla") or 0)) or {}
        from . import contrato_inventa
        datos = _contexto_cliente(cid)
        marcados = [int(x) for x in f.getlist("srv") if str(x).isdigit()]
        datos.update(contrato_inventa.datos(cid, servicio_id=marcados[0] if marcados else 0))  # la velocidad y el precio salen del servicio marcado
        emp = crud.ajustes_leer(["nombre_empresa", "direccion_empresa", "telefono_empresa", "ruc_empresa"])
        u = fila("SELECT nombre, cedula, direccion_principal FROM usuarios WHERE id=:i", i=cid) or {}
        e = html.escape

        def tabla(cab, filas_):
            if not filas_:
                return ""
            return ('<table border="1" cellspacing="0" cellpadding="4" style="border-collapse:collapse;width:100%;font-size:12px"><tr>'
                    + "".join(f"<th>{c}</th>" for c in cab) + "</tr>" + "".join("<tr>" + "".join(f"<td>{e(str(v))}</td>" for v in fl) + "</tr>" for fl in filas_) + "</table>")
        srv = [(f.get(f"srv_plan_{i}"), f.get(f"srv_costo_{i}"), f.get(f"srv_sub_{i}"), f.get(f"srv_baj_{i}")) for i in f.getlist("srv")]
        otr = [(f.get(f"otr_nom_{i}"), f.get(f"otr_costo_{i}")) for i in f.getlist("otr")]
        pro = [tuple(f.get(f"pro_{k}_{i}") for k in ("equipo", "serial", "mac", "precio", "detalle")) for i in f.getlist("pro")]
        datos.update(emp)
        datos.update(nombre_cliente=u.get("nombre", ""), cedula_cliente=u.get("cedula", ""), direccion_principal_cliente=u.get("direccion_principal", ""),
                     numero_contrato=f.get("numero_externo") or "", fecha_inicio=inicio.strftime("%d/%m/%Y"),
                     contrato_inicio=inicio.strftime("%d/%m/%Y"), contrato_fin=fin_d.strftime("%d/%m/%Y") if fin_d else "Indefinido",
                     contrato_duracion=f"{meses} Meses" if meses else "Indefinido", fecha_actual=date.today().strftime("%d/%m/%Y"),
                     firma_cliente="",
                     servicios_contrato=tabla(["Nombre", "Costo", "Subida", "Bajada"], srv),
                     servicios_personalizados_contrato=tabla(["Nombre", "Costo"], otr),
                     productos_contrato=tabla(["Equipo", "Serial", "Mac Address", "Precio", "Detalle"], pro))
        d = crud.completar("contratos", {"idcliente": cid, "titulo": (f.get("titulo") or "")[:100], "inicio": inicio.isoformat(), "fin": fin,
                                         "meses": meses, "html": render(p.get("html") or "", datos), "portal": "on" if f.get("portal") else "",
                                         "operador": _op(request), "estado": int(f.get("estado") or 0), "plantilla": int(f.get("plantilla") or 0),
                                         "firmado": "0000-00-00", "numero_externo": (f.get("numero_externo") or "")[:30],
                                         "logo_contrato": "on" if f.get("logo_contrato") else ""})
        crud.guardar("contratos", "id", 0, d)
        crud.log(cid, _op(request), "Contrato generado")
    except Exception as e:  # noqa: BLE001
        return _ir(f"/clientes/{cid}/contrato/nuevo", error=str(e))
    return _ir(f"/clientes/{cid}?tab=documentos", ok="Contrato generado")


@r.get("/clientes/{cid:int}/contrato/{kid:int}")
def contrato_ver(request: Request, cid: int, kid: int):
    from fastapi.responses import HTMLResponse
    from .pdf import como_pdf
    k = fila("SELECT titulo, html FROM contratos WHERE id=:i AND idcliente=:c", i=kid, c=cid)
    if not k:
        return _ir(f"/clientes/{cid}?tab=documentos", error="Contrato no encontrado")
    return como_pdf(request, HTMLResponse(f"<html><head><meta charset='utf-8'><title>{k['titulo']}</title></head><body>{k['html'] or ''}"
                                          "</body></html>"), f"Contrato Nº {kid} - {k['titulo'] or ''}")


@r.post("/clientes/{cid:int}/contrato/{kid:int}/eliminar")
def contrato_eliminar(request: Request, cid: int, kid: int):
    with engine.begin() as c:
        c.execute(text("DELETE FROM contratos WHERE id=:i AND idcliente=:c"), {"i": kid, "c": cid})
    crud.log(cid, _op(request), "Contrato eliminado")
    return _ir(f"/clientes/{cid}?tab=documentos", ok="Contrato eliminado")



# ---------------------------------------------------------------- Primera factura prorrateada (como MikroWISP)
def factura_prorrateada(cid: int):
    """Factura de servicios desde la instalación hasta el próximo día de pago: costo × días / 30.
    Verificado contra MikroWISP: 130 de 179 clientes nuevos (set-nov 2026) coinciden al céntimo; el resto no tuvo prorrateo."""
    from datetime import timedelta
    from decimal import ROUND_HALF_UP, Decimal
    a = fila("SELECT diapago, diafactura FROM tblavisouser WHERE cliente=:c", c=cid) or {}
    servs = filas("SELECT id, descripcion, costo, instalado FROM tblservicios WHERE idcliente=:c ORDER BY id", c=cid)
    if not servs:
        return None
    inst = min((s["instalado"] for s in servs if s["instalado"] and str(s["instalado"]) > "1900"), default=date.today())
    if isinstance(inst, str):
        inst = date.fromisoformat(inst)
    dia = max(1, min(int(a.get("diapago") or 1), 28))
    venc = inst.replace(day=dia)
    if venc <= inst:
        venc = (venc.replace(day=1) + timedelta(days=32)).replace(day=dia)
    dias = (venc - inst).days
    if dias <= 0 or dias > 31 or valor("SELECT COUNT(*) FROM facturas WHERE idcliente=:c AND tipo=2 AND vencimiento=:v", c=cid, v=venc):
        return None
    lineas = [((s["descripcion"] or "Servicio de internet").strip() + f" ({inst:%d/%m} al {venc - timedelta(days=1):%d/%m})",
               (Decimal(s["costo"] or 0) * dias / 30).quantize(Decimal("0.01"), ROUND_HALF_UP)) for s in servs]
    # plan promocional: los días de instalación van a precio de promoción (día 1 = mes 1 de la promoción)
    from . import promociones
    promos = promociones.de_servicios([int(s_["id"]) for s_ in servs])
    for s_ in servs:
        sp = promos.get(int(s_["id"]))
        lp = promociones.linea_prorrateo(sp, Decimal(s_["costo"] or 0), inst, dias) if sp else None
        if lp:
            lineas.append(lp)
    # Opción B (Julio 2026-12-03): si se instala el mismo día o después de que ya se generaron las facturas de ese
    # vencimiento (venc − días antes), no se crea una factura aparte que vencería en pocos días: los días de instalación
    # quedan pendientes y se suman a la siguiente factura mensual.
    diaf = int(a.get("diafactura") or 0)
    if diaf and inst >= venc - timedelta(days=diaf):
        import json as _json
        with engine.begin() as c:
            c.execute(text("CREATE TABLE IF NOT EXISTS iw_prorrateo_pendiente (id INT AUTO_INCREMENT PRIMARY KEY, cliente INT NOT NULL, "
                           "instalado DATE NOT NULL, lineas TEXT NOT NULL, factura_id INT NULL, creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY (cliente))"))
            c.execute(text("INSERT INTO iw_prorrateo_pendiente (cliente, instalado, lineas) VALUES (:c, :i, :l)"),
                      {"c": cid, "i": inst, "l": _json.dumps([[d_, str(m_)] for d_, m_ in lineas], ensure_ascii=False)})
        return "pendiente"
    total = sum((m for _, m in lineas), Decimal(0))
    sub = (total / Decimal("1.18")).quantize(Decimal("0.01"))
    with engine.begin() as c:
        fid = c.execute(text("INSERT INTO facturas (legal, idcliente, emitido, vencimiento, pago, total, forma, estado, tipo, cobrado, "
                             "iva_igv, sub_total, impuesto, saldo, moneda) VALUES (0, :c, :e, :v, '0000-00-00', :t, '', 'No pagado', 2, 0, "
                             ":igv, :sub, 'NO', 0, 1)"), {"c": cid, "e": inst, "v": venc, "t": total, "igv": total - sub, "sub": sub}).lastrowid
        for d_, m_ in lineas:
            c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, impuesto911, "
                           "clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :m, 0, 1, 18, 0, 0, '', 0, 0)"), {"f": fid, "d": d_, "m": m_})
    return fid
