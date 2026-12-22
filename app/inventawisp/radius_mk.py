"""Ajustes › Freeradius › Routers (BRAS): ver y administrar la configuración RADIUS de cada MikroTik desde Inventa ISP,
en una ventana (modal) por router: lista de servidores (/radius), agregar / editar / eliminar, y los interruptores de
PPP › Secrets › PPP Authentication&Accounting (/ppp/aaa) y de RADIUS › Incoming (CoA).

Leer funciona en cualquier router con usuario API. Escribir solo en los routers autorizados por el administrador
(iw_ajustes 'escritura_routers', igual que el resto de escrituras de Inventa ISP) y cada cambio queda en el log.
"""
import os
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from . import crud, mikrotik
from .db import fila, filas, valor

r = APIRouter()
SERVICIOS = ["ppp", "login", "hotspot", "wireless", "dhcp", "ipsec", "dot1x"]
CAMPOS = ["service", "address", "protocol", "secret", "authentication-port", "accounting-port", "timeout", "src-address",
          "require-message-auth", "accounting-backup", "comment", "disabled"]


def _cmd(api, palabras):
    resp = api._cmd(palabras, validar=False)
    for t, a in resp:
        if t == "!trap":
            raise RuntimeError(a.get("message", "Error del router"))
    return resp


def _ip_servidor(request: Request) -> str:
    """IP del servidor RADIUS que verán los routers (Ajustes › Freeradius); por defecto la IP con la que se entra al sistema."""
    v = valor("SELECT valor FROM iw_ajustes WHERE clave='radius_ip'") or ""
    if v:
        return v
    host = (request.headers.get("host") or "").split(":")[0]
    return host if host.replace(".", "").isdigit() else ""


def leer(sid: int) -> dict:
    api = mikrotik.conectar(sid)
    try:
        lista = api.leer("/radius/print", "=detail=")
        aaa = (api.leer("/ppp/aaa/print") or [{}])[0]
        try:
            entrante = (api.leer("/radius/incoming/print") or [{}])[0]
        except RuntimeError:
            entrante = {}
        ver = ((api.leer("/system/resource/print") or [{}])[0]).get("version", "")
        try:
            prot = estado_proteccion(api)
        except RuntimeError:
            prot = {}
        return {"lista": lista, "aaa": aaa, "incoming": entrante, "version": ver, "prot": prot}
    finally:
        api.cerrar()


def _volver(sid, ok="", error=""):
    q = ("ok=" + quote(ok)) if ok else ("error=" + quote(error))
    return RedirectResponse(f"/ajustes/freeradius/router/{sid}?modal=1&{q}", status_code=303)


@r.get("/ajustes/freeradius/router/{sid:int}")
def ver(request: Request, sid: int, editar: str = "", nuevo: int = 0, clientes: int = 0):
    from .main import pagina
    sv = fila("SELECT id, nodo, ip FROM server WHERE id=:i", i=sid)
    if not sv:
        return RedirectResponse("/ajustes/freeradius?tab=routers", status_code=303)
    datos, err = {}, ""
    try:
        datos = leer(sid)
    except Exception as e:  # noqa: BLE001
        err = f"No se pudo leer el router: {e}"
    actual = next((x for x in datos.get("lista", []) if x.get(".id") == editar), None) if editar else None
    sec = []
    if clientes and not err:
        try:
            sec = secretos(sid)
        except Exception as e:  # noqa: BLE001
            err = f"No se pudieron leer los secrets: {e}"
    from . import radius
    return pagina(request, "radius_router.html", titulo=f"RADIUS · {sv['nodo']}", sv=sv, d=datos, err=err, puede=mikrotik.escritura_autorizada(sid), esp=radius.espejo_resumen(sid), clientes=clientes, sec=sec, prog=_progreso(sid),
                  prot=(datos.get("prot") or {}),
                  actual=actual, nuevo=nuevo, servicios=SERVICIOS, ip_iw=_ip_servidor(request),
                  hay_secreto=bool(os.environ.get("RADIUS_SECRET")), ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""))


@r.post("/ajustes/freeradius/router/{sid:int}/guardar")
async def guardar(request: Request, sid: int):
    if not mikrotik.escritura_autorizada(sid):
        return _volver(sid, error="Este router no está autorizado para escritura (Gestión de Red › Router › Autorizar escritura)")
    f = await request.form()
    rid = (f.get("id") or "").strip()
    servicios = [s for s in SERVICIOS if f.get(f"sv_{s}")]
    if not servicios:
        return _volver(sid, error="Marca al menos un servicio (ppp, hotspot…)")
    campos = {"service": ",".join(servicios), "address": (f.get("address") or "").strip(), "protocol": f.get("protocol") or "udp",
              "authentication-port": f.get("authentication-port") or "1812", "accounting-port": f.get("accounting-port") or "1813",
              "timeout": (f.get("timeout") or "300ms").strip(), "src-address": (f.get("src-address") or "0.0.0.0").strip(),
              "comment": (f.get("comment") or "").strip(), "disabled": "yes" if f.get("disabled") else "no",
              "accounting-backup": "yes" if f.get("accounting-backup") else "no"}
    if campos["timeout"].isdigit():
        campos["timeout"] = campos["timeout"] + "ms"
    if not campos["address"]:
        return _volver(sid, error="Falta la IP del servidor RADIUS (Address)")
    secreto = f.get("secret") or ""
    if f.get("usar_iw"):
        secreto = os.environ.get("RADIUS_SECRET", "")
    if secreto:
        campos["secret"] = secreto
    elif not rid:
        return _volver(sid, error="Falta el secreto (o marca «Usar el secreto de Inventa ISP»)")
    rma = f.get("require-message-auth") or ""
    palabras = (["/radius/set", f"=.id={rid}"] if rid else ["/radius/add"]) + [f"={k}={v}" for k, v in campos.items()]
    if rma:
        palabras.append(f"=require-message-auth={rma}")
    try:
        api = mikrotik.conectar(sid)
        try:
            try:
                _cmd(api, palabras)
            except RuntimeError as e:  # RouterOS antiguo sin require-message-auth: se reintenta sin ese campo
                if rma and ("require-message-auth" in str(e) or "unknown parameter" in str(e)):
                    _cmd(api, [p for p in palabras if not p.startswith("=require-message-auth=")])
                else:
                    raise
        finally:
            api.cerrar()
    except Exception as e:  # noqa: BLE001
        return _volver(sid, error=f"El router no aceptó el cambio: {e}")
    crud.log(0, int(request.state.op["id"]), f"RADIUS en router {sid}: {'editado' if rid else 'agregado'} servidor {campos['address']} "
             f"({campos['service']})")
    return _volver(sid, ok="Servidor RADIUS " + ("actualizado" if rid else "agregado") + " en el router")


@r.post("/ajustes/freeradius/router/{sid:int}/eliminar")
async def eliminar(request: Request, sid: int):
    if not mikrotik.escritura_autorizada(sid):
        return _volver(sid, error="Este router no está autorizado para escritura")
    rid = ((await request.form()).get("id") or "").strip()
    try:
        api = mikrotik.conectar(sid)
        try:
            _cmd(api, ["/radius/remove", f"=.id={rid}"])
        finally:
            api.cerrar()
    except Exception as e:  # noqa: BLE001
        return _volver(sid, error=f"No se pudo eliminar: {e}")
    crud.log(0, int(request.state.op["id"]), f"RADIUS en router {sid}: servidor eliminado ({rid})")
    return _volver(sid, ok="Servidor RADIUS eliminado del router")


@r.post("/ajustes/freeradius/router/{sid:int}/aaa")
async def aaa(request: Request, sid: int):
    """PPP › Secrets › PPP Authentication&Accounting y RADIUS › Incoming (aceptar CoA/desconexiones)."""
    if not mikrotik.escritura_autorizada(sid):
        return _volver(sid, error="Este router no está autorizado para escritura")
    f = await request.form()
    si = lambda k: "yes" if f.get(k) else "no"  # noqa: E731
    interim = (f.get("interim-update") or "5m").strip() or "5m"
    try:
        api = mikrotik.conectar(sid)
        try:
            pal = ["/ppp/aaa/set", f"=use-radius={si('use-radius')}", f"=accounting={si('accounting')}", f"=interim-update={interim}"]
            extra = [f"=use-circuit-id-in-nas-port-id={si('use-circuit-id-in-nas-port-id')}",
                     f"=enable-ipv6-accounting={si('enable-ipv6-accounting')}"]
            try:
                _cmd(api, pal + extra)
            except RuntimeError as e:  # RouterOS antiguo sin esas opciones
                if "unknown parameter" not in str(e):
                    raise
                _cmd(api, pal)
            _cmd(api, ["/radius/incoming/set", f"=accept={si('incoming')}", f"=port={f.get('incoming-port') or '3799'}"])
        finally:
            api.cerrar()
    except Exception as e:  # noqa: BLE001
        return _volver(sid, error=f"El router no aceptó el cambio: {e}")
    crud.log(0, int(request.state.op["id"]), f"RADIUS en router {sid}: PPP use-radius={si('use-radius')}, accounting={si('accounting')}, "
             f"incoming={si('incoming')}")
    return _volver(sid, ok="Ajustes PPP / Incoming guardados en el router")


def estado_routers() -> list[dict]:
    """Para la pestaña Routers (BRAS): cuántos servidores RADIUS tiene y si PPP usa RADIUS (lectura en vivo)."""
    from concurrent.futures import ThreadPoolExecutor

    def uno(sv):
        x = {"id": sv["id"], "nodo": sv["nodo"], "ip": (sv["ip"] or "").split(":")[0], "puede": mikrotik.escritura_autorizada(sv["id"])}
        try:
            d = leer(int(sv["id"]))
            x.update(prot=d.get("prot") or {})
            x.update(n=len(d["lista"]), use_radius=d["aaa"].get("use-radius") == "true", accounting=d["aaa"].get("accounting") == "true",
                     servidores=", ".join(f"{i.get('address', '')} ({i.get('service', '')})" for i in d["lista"]), version=d["version"])
        except Exception as e:  # noqa: BLE001
            x["error"] = str(e)[:120]
        return x
    with ThreadPoolExecutor(8) as ex:
        return list(ex.map(uno, filas("SELECT id, nodo, ip FROM server ORDER BY id")))


@r.post("/ajustes/freeradius/router/{sid:int}/prueba")
def prueba(request: Request, sid: int):
    """Modo prueba: copia los usuarios del router a RADIUS (solo lee el router)."""
    from . import radius
    try:
        x = radius.importar_router(sid)
    except Exception as e:  # noqa: BLE001
        return _volver(sid, error=f"No se pudo leer el router: {e}")
    crud.log(0, int(request.state.op["id"]), f"RADIUS modo prueba router {sid}: {x['usuarios']} usuarios copiados")
    return _volver(sid, ok=f"Modo prueba: {x['usuarios']} usuarios del router copiados a RADIUS con su perfil, velocidad e IP"
                   + (f" ({x['sin_velocidad']} sin velocidad)" if x["sin_velocidad"] else ""))


@r.post("/ajustes/freeradius/router/{sid:int}/prueba/quitar")
def prueba_quitar(request: Request, sid: int):
    from . import radius
    radius.quitar_prueba(sid)
    crud.log(0, int(request.state.op["id"]), f"RADIUS modo prueba router {sid}: desactivado")
    return _volver(sid, ok="Modo prueba desactivado: RADIUS vuelve a usar los datos de Inventa ISP para este router")


# ---------------------------------------------------------------- Proteger (respaldo) y Reparar
MARCA = "#iw-radius"
NW_COMENTARIO = "InventaWISP: respaldo RADIUS"


def _scripts() -> tuple[str, str]:
    abajo = (':log warning "InventaWISP: RADIUS no responde, se habilitan los secrets de respaldo"; '
             f'/ppp secret enable [find where comment~"{MARCA}"]')
    arriba = (':log info "InventaWISP: RADIUS volvio, se deshabilitan los secrets de respaldo"; '
              f'/ppp secret disable [find where comment~"{MARCA}"]')
    return abajo, arriba


def reglas_proteger(sid: int, request: Request) -> list[str]:
    """Texto de lo que hará «Proteger RADIUS» (se muestra antes de aplicar)."""
    ip = _ip_servidor(request) or "IP del servidor RADIUS"
    return [f"Crea un Netwatch «{NW_COMENTARIO}» que cada 20 s abre una conexión TCP a {ip}:1812 (Freeradius vivo).",
            f"Si Freeradius o el enlace caen: habilita los secrets PPP marcados con «{MARCA}» y deja un aviso en el log del router. "
            "Los clientes que reconecten entran con su secret local y siguen navegando.",
            "Cuando Freeradius vuelve: deshabilita esos secrets otra vez (las sesiones abiertas no se cortan; al reconectar vuelven a RADIUS).",
            f"Marca con «{MARCA}» (al final del comentario) los secrets que ya están deshabilitados y existen en RADIUS: son los que "
            "pasaron a RADIUS. Los secrets activos no se tocan.",
            "No cambia velocidades, perfiles, IPs ni la lista de morosos."]


def reglas_reparar(sid: int, request: Request) -> list[str]:
    ip = _ip_servidor(request) or "IP del servidor RADIUS"
    sv = fila("SELECT ip FROM server WHERE id=:i", i=sid) or {}
    return [f"RADIUS › servidor {ip} para PPP: lo crea o corrige (secreto de Inventa ISP, puertos 1812/1813, timeout 300ms, "
            f"Src. Address {(sv.get('ip') or '').split(':')[0]}, Require Message Auth).",
            "PPP › Authentication & Accounting: Use RADIUS = sí, Accounting = sí, Interim Update = 5m.",
            "RADIUS › Incoming: acepta cortes/desconexiones (CoA) en el puerto 3799.",
            "Si el router está protegido, vuelve a crear el Netwatch de respaldo con sus reglas.",
            "Si el router está en modo prueba, vuelve a copiar sus usuarios a RADIUS.",
            "No borra servidores RADIUS de otros, ni secrets, ni colas."]


def estado_proteccion(api) -> dict:
    nw = [x for x in api.leer("/tool/netwatch/print") if x.get("comment") == NW_COMENTARIO]
    marcados = [x for x in api.leer("/ppp/secret/print", "=.proplist=name,comment,disabled") if MARCA in (x.get("comment") or "")]
    return {"protegido": bool(nw), "netwatch": nw[0] if nw else {}, "marcados": len(marcados),
            "marcados_habilitados": sum(1 for x in marcados if x.get("disabled") != "true")}


def proteger(sid: int, request: Request) -> str:
    ip = _ip_servidor(request)
    if not ip:
        raise ValueError("Falta la IP del servidor RADIUS (Ajustes › Freeradius › Ajustes)")
    en_radius = {x["username"] for x in filas("SELECT username FROM radcheck")}
    abajo, arriba = _scripts()
    api = mikrotik.conectar(sid)
    try:
        n = 0
        for s in api.leer("/ppp/secret/print", "=.proplist=.id,name,comment,disabled"):
            com = s.get("comment") or ""
            if s.get("disabled") == "true" and s.get("name") in en_radius and MARCA not in com:
                _cmd(api, ["/ppp/secret/set", f"=.id={s['.id']}", f"=comment={(com + ' ' + MARCA).strip()}"])
                n += 1
        campos = [f"=host={ip}", "=type=tcp-conn", "=port=1812", "=interval=20s", f"=down-script={abajo}", f"=up-script={arriba}",
                  f"=comment={NW_COMENTARIO}", "=disabled=no"]
        nw = [x for x in api.leer("/tool/netwatch/print") if x.get("comment") == NW_COMENTARIO]
        if nw:
            _cmd(api, ["/tool/netwatch/set", f"=.id={nw[0]['.id']}"] + campos)
        else:
            _cmd(api, ["/tool/netwatch/add"] + campos)
        st = estado_proteccion(api)
    finally:
        api.cerrar()
    return f"Router protegido: Netwatch activo y {st['marcados']} secret(s) de respaldo ({n} marcados ahora)"


def quitar_proteccion(sid: int) -> str:
    api = mikrotik.conectar(sid)
    try:
        for x in api.leer("/tool/netwatch/print"):
            if x.get("comment") == NW_COMENTARIO:
                _cmd(api, ["/tool/netwatch/remove", f"=.id={x['.id']}"])
    finally:
        api.cerrar()
    return "Protección quitada: se eliminó el Netwatch (los secrets marcados siguen como están)"


def reparar(sid: int, request: Request) -> str:
    from . import radius
    ip = _ip_servidor(request)
    secreto = os.environ.get("RADIUS_SECRET", "")
    if not ip or not secreto:
        raise ValueError("Falta la IP del servidor RADIUS o el secreto en el servidor")
    sv = fila("SELECT ip FROM server WHERE id=:i", i=sid) or {}
    src = (sv.get("ip") or "").split(":")[0] or "0.0.0.0"
    hechos = []
    api = mikrotik.conectar(sid)
    try:
        nuestros = [x for x in api.leer("/radius/print") if x.get("address") == ip]
        base = ["=service=ppp", f"=address={ip}", f"=secret={secreto}", "=authentication-port=1812", "=accounting-port=1813",
                "=timeout=300ms", f"=src-address={src}", "=disabled=no", "=comment=InventaWISP"]
        try:
            if nuestros:
                _cmd(api, ["/radius/set", f"=.id={nuestros[0]['.id']}"] + base + ["=require-message-auth=yes-for-request-resp"])
            else:
                _cmd(api, ["/radius/add"] + base + ["=require-message-auth=yes-for-request-resp"])
        except RuntimeError as e:
            if "unknown parameter" not in str(e):
                raise
            _cmd(api, (["/radius/set", f"=.id={nuestros[0]['.id']}"] if nuestros else ["/radius/add"]) + base)
        hechos.append("servidor RADIUS " + ("corregido" if nuestros else "creado"))
        _cmd(api, ["/ppp/aaa/set", "=use-radius=yes", "=accounting=yes", "=interim-update=5m"])
        hechos.append("PPP usa RADIUS con accounting")
        try:
            _cmd(api, ["/radius/incoming/set", "=accept=yes", "=port=3799"])
            hechos.append("Incoming (CoA) activo")
        except RuntimeError:
            pass
        protegido = estado_proteccion(api)["protegido"]
    finally:
        api.cerrar()
    if protegido:
        proteger(sid, request)
        hechos.append("Netwatch de respaldo renovado")
    if sid in radius.routers_prueba():
        radius.importar_router(sid)
        hechos.append("usuarios del modo prueba copiados de nuevo")
    return "Reparado: " + ", ".join(hechos)


@r.post("/ajustes/freeradius/router/{sid:int}/proteger")
async def proteger_ruta(request: Request, sid: int):
    if not mikrotik.escritura_autorizada(sid):
        return RedirectResponse("/ajustes/freeradius?tab=routers&error=" + quote("Router sin escritura autorizada"), status_code=303)
    quitar = (await request.form()).get("quitar")
    try:
        msg = quitar_proteccion(sid) if quitar else proteger(sid, request)
    except Exception as e:  # noqa: BLE001
        return RedirectResponse("/ajustes/freeradius?tab=routers&error=" + quote(f"No se pudo: {e}"), status_code=303)
    crud.log(0, int(request.state.op["id"]), f"RADIUS router {sid}: {msg}")
    return RedirectResponse("/ajustes/freeradius?tab=routers&ok=" + quote(msg), status_code=303)


@r.post("/ajustes/freeradius/router/{sid:int}/reparar")
def reparar_ruta(request: Request, sid: int):
    if not mikrotik.escritura_autorizada(sid):
        return RedirectResponse("/ajustes/freeradius?tab=routers&error=" + quote("Router sin escritura autorizada"), status_code=303)
    try:
        msg = reparar(sid, request)
    except Exception as e:  # noqa: BLE001
        return RedirectResponse("/ajustes/freeradius?tab=routers&error=" + quote(f"No se pudo reparar: {e}"), status_code=303)
    crud.log(0, int(request.state.op["id"]), f"RADIUS router {sid}: {msg}")
    return RedirectResponse("/ajustes/freeradius?tab=routers&ok=" + quote(msg), status_code=303)


# ---------------------------------------------------------------- Pasar clientes a RADIUS (por router)
def secretos(sid: int) -> list[dict]:
    """Secrets PPP del router con su estado frente a RADIUS: local / radius / respaldo habilitado / no está en RADIUS."""
    en_radius = {x["username"] for x in filas("SELECT username FROM radcheck")}
    api = mikrotik.conectar(sid)
    try:
        sec = api.leer("/ppp/secret/print", "=.proplist=.id,name,profile,remote-address,comment,disabled")
        act = {a["name"]: a for a in api.leer("/ppp/active/print", "=.proplist=name,uptime,radius")}
    finally:
        api.cerrar()
    out = []
    for s in sec:
        com = s.get("comment") or ""
        marcado = MARCA in com
        if s["name"] not in en_radius:
            est = "fuera"
        elif marcado and s.get("disabled") == "true":
            est = "radius"
        elif marcado:
            est = "respaldo"
        else:
            est = "local"
        a = act.get(s["name"]) or {}
        out.append({"id": s[".id"], "nombre": s["name"], "perfil": s.get("profile", ""), "ip": s.get("remote-address", ""),
                    "cliente": com.replace(MARCA, "").strip(), "estado": est, "en_linea": bool(a), "por_radius": a.get("radius") == "true"})
    return out


def _progreso(sid: int, d: dict | None = None) -> dict:
    import json
    from sqlalchemy import text as _t
    from .db import engine
    clave = f"radius_migracion_{sid}"
    if d is None:
        try:
            return json.loads(valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c=clave) or "{}")
        except ValueError:
            return {}
    with engine.begin() as c:
        c.execute(_t("REPLACE INTO iw_ajustes (clave, valor) VALUES (:c, :v)"), {"c": clave, "v": json.dumps(d, ensure_ascii=False)})
    return d


def _mover(sid: int, nombres: list[str], a_radius: bool, op: int, lote: int = 5, pausa: int = 8):
    """Trabajo en segundo plano: marca y deshabilita (o habilita y desmarca) los secrets y reinicia de a pocos las
    sesiones abiertas para que reconecten por RADIUS (o por el secret local)."""
    import time as _t
    from datetime import datetime as _dt
    prog = {"accion": "a RADIUS" if a_radius else "a local", "total": len(nombres), "hechos": 0, "reconectados": 0,
            "estado": "en curso", "inicio": _dt.now().strftime("%d/%m/%Y %H:%M:%S"), "errores": []}
    _progreso(sid, prog)
    try:
        api = mikrotik.conectar(sid)
        try:
            sec = {s["name"]: s for s in api.leer("/ppp/secret/print", "=.proplist=.id,name,comment,disabled")}
            for n in nombres:
                s = sec.get(n)
                if not s:
                    continue
                com = (s.get("comment") or "").replace(MARCA, "").strip()
                try:
                    if a_radius:
                        _cmd(api, ["/ppp/secret/set", f"=.id={s['.id']}", f"=comment={(com + ' ' + MARCA).strip()}", "=disabled=yes"])
                    else:
                        _cmd(api, ["/ppp/secret/set", f"=.id={s['.id']}", f"=comment={com}", "=disabled=no"])
                    prog["hechos"] += 1
                except RuntimeError as e:
                    prog["errores"].append(f"{n}: {e}")
            _progreso(sid, prog)
            # reconexión escalonada de los que están en línea con el modo contrario
            act = [a for a in api.leer("/ppp/active/print", "=.proplist=.id,name,radius") if a["name"] in set(nombres)
                   and ((a.get("radius") != "true") if a_radius else (a.get("radius") == "true"))]
            for i in range(0, len(act), lote):
                for a in act[i:i + lote]:
                    try:
                        _cmd(api, ["/ppp/active/remove", f"=.id={a['.id']}"])
                        prog["reconectados"] += 1
                    except RuntimeError:
                        pass
                _progreso(sid, prog)
                if i + lote < len(act):
                    _t.sleep(pausa)
        finally:
            api.cerrar()
        prog["estado"] = "terminado"
    except Exception as e:  # noqa: BLE001
        prog["estado"] = "error"
        prog["errores"].append(str(e)[:200])
    prog["fin"] = _dt.now().strftime("%d/%m/%Y %H:%M:%S")
    _progreso(sid, prog)
    crud.log(0, op, f"RADIUS router {sid}: {prog['hechos']} secret(s) pasados {prog['accion']}, {prog['reconectados']} reconectados")


@r.post("/ajustes/freeradius/router/{sid:int}/mover")
async def mover(request: Request, sid: int):
    import threading
    from . import radius
    if not mikrotik.escritura_autorizada(sid):
        return _volver(sid, error="Este router no está autorizado para escritura")
    f = await request.form()
    a_radius = f.get("destino") != "local"
    nombres = [x for x in f.getlist("u") if x]
    if not nombres:
        return _volver(sid, error="No seleccionaste clientes")
    if _progreso(sid).get("estado") == "en curso":
        return _volver(sid, error="Ya hay un cambio en curso en este router; espera a que termine")
    if a_radius:
        if not radius.estado()["activo"]:
            return _volver(sid, error="Freeradius está apagado: inícialo antes de pasar clientes a RADIUS")
        api = mikrotik.conectar(sid)
        try:
            protegido = estado_proteccion(api)["protegido"]
        finally:
            api.cerrar()
        if not protegido:
            return _volver(sid, error="Primero protege el router (icono del escudo): sin respaldo, si RADIUS cae esos clientes no podrían reconectar")
        en_radius = {x["username"] for x in filas("SELECT username FROM radcheck")}
        nombres = [n for n in nombres if n in en_radius]
    threading.Thread(target=_mover, args=(sid, nombres, a_radius, int(request.state.op["id"])), daemon=True).start()
    return RedirectResponse(f"/ajustes/freeradius/router/{sid}?modal=1&clientes=1&ok=" +
                            quote(f"Pasando {len(nombres)} cliente(s) {'a RADIUS' if a_radius else 'a secret local'}: se reconectan de a 5"),
                            status_code=303)
