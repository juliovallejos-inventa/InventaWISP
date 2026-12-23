"""Gestión de Red › Routers › Proteger: bloquea el web-proxy y el DNS del MikroTik desde los enlaces hacia la red.

Funciona en cualquier router de clientes con conexión API, también en los que se agreguen después, y NO depende de
iw_ajustes 'escritura_routers' (esa lista habilita además RADIUS). Nunca escribe solo: la ventana lee el router, propone los
enlaces, muestra las líneas exactas y solo aplica esas mismas líneas cuando el operador confirma.

Las 3 reglas son iguales en todos los routers (Julio 23/12): DROP en la cadena input de lo que entra por la lista de interfaces
RED-INVENTA hacia el puerto del web-proxy (tcp) y el 53 (tcp y udp). Lo propio de cada router son los miembros de la lista.
Solo se agrega o quita lo que lleva el comentario «InventaWISP: proteger …». WinBox, la API, OSPF y BGP no se tocan, y si el
puerto del web-proxy coincide con el de una administración del router, no se aplica nada.
"""
import hashlib
import ipaddress
import re
from datetime import datetime
from html import escape

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

from . import crud, mikrotik
from .db import engine, fila, filas, una_vez

r = APIRouter()
MARCA = "InventaWISP: proteger"
C_PROXY, C_DNS, C_LISTA = f"{MARCA} webproxy", f"{MARCA} DNS cache", f"{MARCA} enlaces"
LISTA = "RED-INVENTA"
FILTRO, LISTAS, MIEMBROS = "/ip/firewall/filter", "/interface/list", "/interface/list/member"
CLIENTES = ("pppoe-in", "l2tp-in", "pptp-in", "sstp-in", "ovpn-in", "loopback")  # sesiones de clientes: nunca son un enlace
ADMIN = ("ftp", "ssh", "telnet", "winbox", "www", "www-ssl", "api", "api-ssl")
RESERVADOS = {"22": "SSH", "179": "BGP", "1687": "WinBox", "8291": "WinBox", "8728": "API", "8729": "API-SSL", "8738": "API"}
DESHACER = (f'/ip firewall filter remove [find where comment~"^{MARCA}"]\n'
            f"/interface list member remove [find where list={LISTA}]\n/interface list remove [find where name={LISTA}]")


class NoAplicable(Exception):
    """Motivo, para el operador, por el que no se puede proteger este router."""


# ---------------------------------------------------------------- lectura del router
def _enlaces_ospf(api) -> dict[str, str]:
    """{interface: IP del vecino} de los vecinos OSPF en Full (vacío si el router no usa OSPF)."""
    try:
        vecinos = [x for x in api.leer("/routing/ospf/neighbor/print") if x.get("state", "").lower().startswith("full")]
    except RuntimeError:
        return {}
    redes = []
    for a in api.leer("/ip/address/print", "=.proplist=address,network,interface,actual-interface,disabled"):
        if a.get("disabled") != "true":
            try:
                redes.append((ipaddress.ip_interface(a.get("address", "")).network, a.get("network"), a.get("actual-interface") or a.get("interface", "")))
            except ValueError:
                pass
    out = {}
    for v in vecinos:
        try:
            ip = ipaddress.ip_address(v.get("address", "").split("%")[0])
        except ValueError:
            continue
        for red, punto, ifaz in redes:
            if ip in red or str(ip) == punto:
                out.setdefault(ifaz, str(ip))
    return out


def leer(api, wan: str = "") -> dict:
    """Todo lo que necesita el plan, solo con lecturas."""
    px = (api.leer("/ip/proxy/print", "=.proplist=enabled,port") or [{}])[0]
    dns = (api.leer("/ip/dns/print", "=.proplist=allow-remote-requests") or [{}])[0]
    reglas = api.leer("/ip/firewall/filter/print", "=.proplist=.id,chain,action,comment,protocol,dst-port,in-interface,in-interface-list,disabled,dynamic")
    nat = api.leer("/ip/firewall/nat/print", "=.proplist=chain,action,to-ports,in-interface,disabled")
    # solo los de administración: RouterOS recientes también listan ahí el DNS, el web-proxy y las conexiones abiertas
    admin = [x for x in api.leer("/ip/service/print", "=.proplist=name,port,disabled") if x.get("name") in ADMIN]
    servicios = {x.get("port", ""): x["name"] for x in admin if x.get("disabled") != "true"}
    apagados = {x.get("port", ""): x["name"] for x in admin if x.get("disabled") == "true"}
    ospf = _enlaces_ospf(api)
    try:
        ruta = mikrotik.wan_detectada(api)
    except RuntimeError:
        ruta = ""
    lista = next((x for x in api.leer(f"{LISTAS}/print", "=.proplist=.id,name,comment") if x.get("name") == LISTA), None)
    miembros = [x for x in api.leer(f"{MIEMBROS}/print", "=.proplist=.id,list,interface,disabled") if x.get("list") == LISTA]
    con_regla = {x.get("in-interface") for x in reglas if _nuestra(x)}
    en_lista = {x.get("interface") for x in miembros}
    enlaces = []
    for i in api.leer("/interface/print", "=.proplist=name,type,comment,running,disabled,dynamic,slave"):
        n = i.get("name", "")
        if not n or i.get("type") in CLIENTES or i.get("dynamic") == "true":
            continue
        motivos = ([f"vecino OSPF {ospf[n]}"] if n in ospf else []) + (["salida a internet (ruta por defecto)"] if n == ruta else []) \
            + (["WAN elegida en la ficha"] if n == wan else []) + (["ya tiene reglas de Proteger"] if n in con_regla else []) \
            + ([f"ya está en {LISTA}"] if n in en_lista else [])
        if not motivos and (i.get("disabled") == "true" or i.get("slave") == "true"):
            continue  # un puerto dentro de un bridge no sirve como in-interface
        enlaces.append({"nombre": n, "tipo": i.get("type", ""), "comentario": i.get("comment", ""), "activa": i.get("running") == "true",
                        "motivos": motivos, "propuesto": bool(motivos),
                        # con la lista ya puesta manda lo que tiene; si no, se proponen los enlaces detectados
                        "marcado": n in en_lista if miembros else bool(motivos)})
    enlaces.sort(key=lambda x: (not x["marcado"], not x["propuesto"], x["nombre"].lower()))
    return {"proxy_puerto": px.get("port", ""), "proxy_activo": px.get("enabled") == "true",
            "dns_remoto": dns.get("allow-remote-requests") == "true", "reglas": reglas, "servicios": servicios, "apagados": apagados, "enlaces": enlaces,
            "lista": lista, "miembros": miembros,
            "avisos_corte": [x for x in nat if x.get("action") == "redirect" and x.get("disabled") != "true"]}


def _nuestra(regla: dict) -> bool:
    return str(regla.get("comment", "")).startswith(MARCA)


# ---------------------------------------------------------------- plan (sin tocar el router)
def _q(v: str) -> str:
    """Valor como se escribe en la terminal de RouterOS: entre comillas si lleva espacios u otros símbolos."""
    v = str(v)
    return v if re.fullmatch(r"[\w.,*-]+", v, re.ASCII) else '"' + re.sub(r'([\\"$])', r"\\\1", v).replace("?", "\\3F") + '"'


def linea(op: dict) -> str:
    """La operación tal como se escribiría en la terminal del router."""
    menu = "/" + op["ruta"].strip("/").replace("/", " ")
    if op["accion"] == "add":
        return f"{menu} add " + " ".join(f"{k}={_q(v)}" for k, v in op["campos"].items())
    return f"# {op['que']}\n{menu} remove {op['campos']['id']}"


def _add(ruta: str, **campos) -> dict:
    return {"accion": "add", "ruta": ruta, "campos": campos}


def _remove(ruta: str, x: dict) -> dict:
    que = f"quita {x.get('interface', '')} de {LISTA}" if ruta == MIEMBROS else (f"quita la lista {LISTA}" if ruta == LISTAS else
          f"quita la regla {x.get('protocol', '')} {x.get('dst-port', '')} en {x.get('in-interface-list') or x.get('in-interface', '')}")
    return {"accion": "remove", "ruta": ruta, "campos": {"id": x[".id"]}, "que": que}


def _huella(lineas: list[str]) -> str:
    return hashlib.sha256("\n".join(lineas).encode()).hexdigest()


def _validar_puerto(d: dict, puerto_api: int) -> str:
    puerto = d["proxy_puerto"]
    partes = puerto.split(",")
    if not puerto or not all(p.isdigit() and 0 < int(p) < 65536 for p in partes):
        raise NoAplicable("No se pudo leer el puerto del web-proxy del router: no se aplica nada")
    for p in partes:
        uso = d["servicios"].get(p) or RESERVADOS.get(p) or ("la API de Inventa ISP" if p == str(puerto_api) else "")
        if uso:
            raise NoAplicable(f"El web-proxy de este router usa el puerto {p}, que también es de {uso}. "
                              "Bloquearlo podría dejarte sin acceso: no se aplica nada")
    if "53" in d["servicios"] or puerto_api == 53:
        raise NoAplicable("Un servicio de administración de este router usa el puerto 53. Bloquearlo podría dejarte sin acceso: no se aplica nada")
    return puerto


def planear(d: dict, enlaces: list[str], puerto_api: int) -> dict:
    """Lo que falta para que la lista tenga justo esos enlaces y estén las 3 reglas. Repetirlo no duplica nada. Primero se
    agrega lo nuevo y al final se quitan las reglas anteriores del botón (las de Cayaltí, por interface suelta)."""
    puerto = _validar_puerto(d, puerto_api)
    if d["lista"] and not _nuestra(d["lista"]):
        raise NoAplicable(f"El router ya tiene una lista de interfaces {LISTA} que no creó Inventa ISP. Revísala o cámbiale el nombre: no se aplica nada")
    enlaces = list(dict.fromkeys(enlaces))
    puestos = {x.get("interface") for x in d["miembros"]}
    validos = {x["nombre"] for x in d["enlaces"]}
    if malos := [x for x in enlaces if x not in validos]:
        raise NoAplicable("Enlace no válido en este router: " + ", ".join(malos))
    agregar, quitar, avisos, ya = [], [], [], []
    avisos += [f"{x['interface']} está en {LISTA} pero deshabilitado en el router: habilítalo en WinBox (Interfaces › Interface List)."
               for x in d["miembros"] if x.get("disabled") == "true" and x.get("interface") in enlaces]
    if not d["lista"]:
        agregar.append(_add(LISTAS, name=LISTA, comment=C_LISTA))
    agregar += [_add(MIEMBROS, list=LISTA, interface=x, comment=C_LISTA) for x in enlaces if x not in puestos]
    ya += [f"{x} en {LISTA}" for x in enlaces if x in puestos]

    entrada = [x for x in d["reglas"] if x.get("chain") == "input" and x.get("disabled") != "true" and x.get("dynamic") != "true"]
    # RouterOS decide con la primera regla que coincide: si antes hay una que acepta, las nuestras van delante de ella
    corte = next((n for n, x in enumerate(entrada) if x.get("action", "accept") in ("accept", "jump", "return")), len(entrada))
    utiles, conservar = entrada[:corte], set()
    for proto, dst, com in (("tcp", puerto, C_PROXY), ("udp", "53", C_DNS), ("tcp", "53", C_DNS)):
        regla = {"chain": "input", "in-interface-list": LISTA, "protocol": proto, "dst-port": dst, "action": "drop"}
        puesta = next((x for x in utiles if _nuestra(x) and not x.get("in-interface") and all(x.get(k) == v for k, v in regla.items())), None)
        if puesta:
            conservar.add(puesta[".id"])
            ya.append(f"regla {proto} {dst}")
        else:
            agregar.append(_add(FILTRO, **regla, comment=com, **({"place-before": entrada[corte][".id"]} if corte < len(entrada) else {})))
    quitar += [_remove(FILTRO, x) for x in _quitables(d) if x[".id"] not in conservar]
    quitar += [_remove(MIEMBROS, x) for x in d["miembros"] if x.get("interface") not in enlaces]

    for e in d["enlaces"]:
        n = e["nombre"]
        if n not in enlaces:
            if e["propuesto"]:
                avisos.append(f"{n} parece un enlace hacia la red ({', '.join(e['motivos'])}) y no está marcado: por ahí no se bloqueará.")
            continue
        if any(x.get("in-interface") == n for x in d["avisos_corte"]):
            avisos.append(f"El aviso de corte de este router recibe clientes directamente por {n}: si lo bloqueas ahí, esos clientes no verán el aviso.")
        if e["tipo"] == "bridge":
            avisos.append(f"{n} es un bridge: confirma que no entren clientes por ahí.")
    for p in dict.fromkeys(puerto.split(",") + ["53"]):  # p. ej. Motupe y Jaén: www apagado en el 8080, igual que el web-proxy
        if p in d["apagados"]:
            avisos.append(f"El servicio {d['apagados'][p]} está apagado y tiene el puerto {p}. No te afecta ahora; si algún día lo enciendes "
                          "en ese puerto, no se podrá entrar a él por los enlaces marcados.")
    if d["dns_remoto"]:
        avisos.append("Este router responde DNS a otros equipos. Los que lo consulten a través de los enlaces marcados dejarán de recibir respuesta.")
    lineas = [linea(x) for x in agregar + quitar]
    return {"agregar": agregar, "quitar": quitar, "lineas": lineas, "ya": ya, "avisos": avisos, "huella": _huella(lineas)}


def _quitables(d: dict) -> list[dict]:
    return [x for x in d["reglas"] if _nuestra(x)]


def planear_quitar(d: dict) -> list[dict]:
    """Todo lo que puso el botón: reglas, miembros y, al final, la lista (si la lista es nuestra)."""
    ops = [_remove(FILTRO, x) for x in _quitables(d)]
    if d["lista"] and _nuestra(d["lista"]):
        ops += [_remove(MIEMBROS, x) for x in d["miembros"]] + [_remove(LISTAS, d["lista"])]
    return ops


# ---------------------------------------------------------------- corazón de la lista (Julio 23/12)
VIGENCIA_H = 24  # pasado este tiempo sin poder leer el router, el corazón vuelve a «sin comprobar»
CORAZONES = {"si": ("fa-solid fa-heart", "#2e9e44", "Protegido"),
             "parcial": ("fa-solid fa-heart-crack", "#e08a00", "Protección incompleta"),
             "no": ("fa-solid fa-heart", "#e05545", "Sin proteger"),
             "na": ("fa-solid fa-heart-circle-exclamation", "#7a5cc0", "No se puede proteger"),
             "": ("fa-regular fa-heart", "#8a94a0", "Sin comprobar")}


@una_vez
def _tabla():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_router_proteger (server_id INT PRIMARY KEY, estado VARCHAR(10) NOT NULL, "
                       "detalle VARCHAR(500) NOT NULL DEFAULT '', revisado DATETIME NOT NULL)"))


def evaluar(d: dict, puerto_api: int) -> tuple[str, str]:
    """(estado, detalle) con lo que hay puesto en el router: si / parcial / no / na (no aplicable)."""
    miembros = [x.get("interface", "") for x in d["miembros"] if x.get("disabled") != "true"]
    if not planear_quitar(d):
        try:
            planear(d, [x["nombre"] for x in d["enlaces"] if x["propuesto"]], puerto_api)
        except NoAplicable as e:
            return "na", str(e)
        return "no", ""
    faltan = [x["nombre"] for x in d["enlaces"] if x["propuesto"] and x["nombre"] not in miembros]
    try:
        completo = bool(miembros) and not planear(d, miembros, puerto_api)["lineas"]
    except NoAplicable as e:
        return "parcial", str(e)
    if not completo:
        return "parcial", "Faltan reglas o hay reglas anteriores: abre Proteger para ver qué falta"
    return ("parcial", "Enlaces sin bloquear: " + ", ".join(faltan)) if faltan else ("si", "Enlaces: " + ", ".join(miembros))


def comprobar(rid: int, api) -> None:
    """Lee el router y guarda su estado para la lista. Lo llaman la revisión de cada hora y la ventana Proteger."""
    _guardar_estado(rid, leer(api, mikrotik.wan_guardada(rid)))


def _guardar_estado(rid: int, d: dict) -> None:
    _tabla()
    estado, detalle = evaluar(d, _puerto_api(rid))
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_router_proteger (server_id, estado, detalle, revisado) VALUES (:i, :e, :d, :r)"),
                  {"i": rid, "e": estado, "d": detalle[:500], "r": datetime.now().replace(microsecond=0)})


def _releer(rid: int, api) -> None:
    """Después de aplicar o quitar: si la lectura falla, el corazón queda «sin comprobar» en vez de mostrar lo anterior."""
    try:
        comprobar(rid, api)
    except Exception:  # noqa: BLE001
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_router_proteger WHERE server_id=:i"), {"i": rid})


def _corazon(rid: int, x: dict | None) -> str:
    fecha = x["revisado"].strftime("%d/%m/%Y %H:%M") if x else ""
    vigente = bool(x) and (datetime.now() - x["revisado"]).total_seconds() < VIGENCIA_H * 3600
    icono, color, nombre = CORAZONES[x["estado"] if vigente else ""]
    t = nombre + (f". {x['detalle']}" if vigente and x["detalle"] else "") + \
        (f". Comprobado: {fecha}" if vigente else (f". Última lectura: {fecha}" if x else ""))
    return f'<i class="{icono}" data-corazon="{rid}" role="img" style="color:{color}" title="{escape(t)}" aria-label="{escape(t)}"></i>'


def corazones(ids: list[int]) -> dict[int, str]:
    """HTML del corazón de cada router con lo último guardado: no consulta ningún router."""
    _tabla()
    g = {int(x["server_id"]): x for x in filas("SELECT * FROM iw_router_proteger")}
    return {i: _corazon(i, g.get(i)) for i in ids}


# ---------------------------------------------------------------- escritura
def _quitar_ops(api, ops: list[dict]) -> int:
    """Ejecuta esos «remove»; devuelve cuántos fallaron (se intenta con todos)."""
    fallas = 0
    for op in ops:
        try:
            api.escribir_regla("remove", ruta=op["ruta"], **op["campos"])
        except Exception:  # noqa: BLE001
            fallas += 1
    return fallas


def _propios(api) -> dict[tuple, dict]:
    """{(ruta, .id): fila} de todo lo que lleva la marca de Proteger."""
    out = {}
    for ruta in (FILTRO, MIEMBROS, LISTAS):  # en el orden en que se deben quitar
        for x in api.leer(f"{ruta}/print"):
            if _nuestra(x):
                out[ruta, x[".id"]] = x
    return out


def aplicar(api, plan: dict, reconectar) -> int:
    """Agrega lo nuevo, comprueba que Inventa ISP todavía puede entrar con una conexión nueva y recién entonces quita lo
    anterior. Si algo falla antes, deshace por la conexión que sigue abierta. Devuelve cuántos «remove» finales fallaron."""
    previos = _propios(api)

    def agregados():
        return [_remove(k[0], x) for k, x in _propios(api).items() if k not in previos]
    try:
        for op in plan["agregar"]:
            api.escribir_regla("add", ruta=op["ruta"], **op["campos"])
        if len(agregados()) != len(plan["agregar"]):
            raise RuntimeError("el router no guardó todas las líneas")
        if plan["agregar"]:
            reconectar().cerrar()
    except Exception as e:  # noqa: BLE001
        try:
            quedan = _quitar_ops(api, agregados())
        except Exception:  # noqa: BLE001 - se perdió también la conexión abierta
            quedan = 1
        raise RuntimeError(f"{e}. " + (f"No se pudo deshacer todo; en la terminal del router ejecuta:\n{DESHACER}" if quedan
                                       else "Se quitó lo que se había agregado.")) from e
    return _quitar_ops(api, plan["quitar"])


# ---------------------------------------------------------------- pantalla
def _error(texto: str, **mas) -> JSONResponse:
    return JSONResponse({"ok": False, "salida": texto, **mas})


def _puerto_api(rid: int) -> int:
    return int((mikrotik.credenciales(rid) or {}).get("puerto") or 0)


def _operador(request: Request) -> int:
    return int((request.state.op or {}).get("id") or 0)


@r.get("/red/routers/{rid:int}/proteger")
def ventana(request: Request, rid: int):
    from .main import pagina
    sv = fila("SELECT id, nodo FROM server WHERE id=:i", i=rid)
    if not sv:
        return RedirectResponse("/red/routers", status_code=303)
    return pagina(request, "router_proteger.html", titulo=f"Proteger · {sv['nodo']}", sv=sv, deshacer=DESHACER)


@r.get("/red/routers/{rid:int}/proteger/leer.json")
def leer_json(rid: int):
    """Enlaces del router y cuáles se proponen (solo lectura)."""
    try:
        api = mikrotik.conectar(rid)
        try:
            d = leer(api, mikrotik.wan_guardada(rid))
        finally:
            api.cerrar()
        _guardar_estado(rid, d)
    except Exception as e:  # noqa: BLE001
        return _error(f"No se pudo leer el router: {e}")
    return JSONResponse({"ok": True, "enlaces": d["enlaces"], "proxy_puerto": d["proxy_puerto"], "proxy_activo": d["proxy_activo"],
                         "dns_remoto": d["dns_remoto"], "puestas": len(planear_quitar(d)), "corazon": corazones([rid])[rid]})


@r.post("/red/routers/{rid:int}/proteger")
async def proteger(request: Request, rid: int):
    """Sin huella: vista previa. Con la huella de la vista previa: aplica, solo si las líneas siguen siendo las mismas."""
    from starlette.concurrency import run_in_threadpool
    f = await request.form()
    return await run_in_threadpool(_proteger, rid, _operador(request), [x for x in f.getlist("enlace") if x], str(f.get("huella") or ""))


def _proteger(rid: int, op: int, enlaces: list[str], huella: str):
    sv = fila("SELECT nodo FROM server WHERE id=:i", i=rid)
    if not sv:
        return _error("Router no encontrado")
    if not enlaces:
        return _error("Marca al menos un enlace")
    try:
        api = mikrotik.conectar(rid)
    except Exception as e:  # noqa: BLE001
        return _error(f"No se pudo conectar con el router: {e}")
    try:
        plan = planear(leer(api, mikrotik.wan_guardada(rid)), enlaces, _puerto_api(rid))
        previa = {"lineas": plan["lineas"], "ya": plan["ya"], "avisos": plan["avisos"], "huella": plan["huella"]}
        if not huella:
            return JSONResponse({"ok": True, **previa})
        if huella != plan["huella"]:
            return _error("El router cambió desde la vista previa y no se aplicó nada. Revisa las líneas nuevas y confirma otra vez.", previa=previa)
        if not plan["lineas"]:
            return JSONResponse({"ok": True, "aplicado": True, "salida": "Esos enlaces ya estaban protegidos: no se cambió nada."})
        try:
            fallas = aplicar(api, plan, lambda: mikrotik.conectar(rid))
        except Exception as e:  # noqa: BLE001
            crud.log(0, op, f"Proteger router {sv['nodo']}: falló ({e})")
            _releer(rid, api)
            return _error(f"No se pudo proteger: {e}")
        _releer(rid, api)
    except NoAplicable as e:
        return _error(str(e))
    except Exception as e:  # noqa: BLE001
        return _error(f"No se pudo leer el router: {e}")
    finally:
        api.cerrar()
    crud.log(0, op, f"Proteger router {sv['nodo']}: {len(plan['agregar'])} líneas agregadas y {len(plan['quitar']) - fallas} quitadas. "
                    f"Enlaces en {LISTA}: {', '.join(dict.fromkeys(enlaces))}")
    if fallas:
        return _error(f"El router quedó protegido, pero no se pudieron quitar {fallas} líneas anteriores. Revisa la vista previa y aplica otra vez.")
    return JSONResponse({"ok": True, "aplicado": True, "salida": "Listo: el router quedó protegido en los enlaces marcados. "
                         "Inventa ISP comprobó que puede volver a conectarse por la API."})


@r.post("/red/routers/{rid:int}/proteger/quitar")
async def quitar(request: Request, rid: int):
    from starlette.concurrency import run_in_threadpool
    f = await request.form()
    return await run_in_threadpool(_quitar, rid, _operador(request), str(f.get("huella") or ""))


def _quitar(rid: int, op: int, huella: str):
    sv = fila("SELECT nodo FROM server WHERE id=:i", i=rid)
    if not sv:
        return _error("Router no encontrado")
    try:
        api = mikrotik.conectar(rid)
        try:
            ops = planear_quitar(leer(api))
            lineas = [linea(x) for x in ops]
            if huella != _huella(lineas):
                previa = {"lineas": lineas, "huella": _huella(lineas)}
                if huella:
                    return _error("El router cambió desde la vista previa y no se quitó nada. Revisa y confirma otra vez.")
                return JSONResponse({"ok": True, **previa})
            fallas = _quitar_ops(api, ops)
            _releer(rid, api)
        finally:
            api.cerrar()
    except Exception as e:  # noqa: BLE001
        return _error(f"No se pudo conectar o leer el router: {e}")
    crud.log(0, op, f"Proteger router {sv['nodo']}: protección quitada" + (f", {fallas} líneas no se pudieron quitar" if fallas else ""))
    if fallas:
        return _error(f"No se pudo quitar todo ({fallas} de {len(ops)}). En la terminal del router ejecuta:\n{DESHACER}")
    return JSONResponse({"ok": True, "aplicado": True, "salida": "Listo: se quitaron las reglas y la lista que puso Proteger."})
