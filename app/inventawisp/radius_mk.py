"""Ajustes › Freeradius › Routers (BRAS): ver y administrar la configuración RADIUS de cada MikroTik desde InventaWISP,
en una ventana (modal) por router: lista de servidores (/radius), agregar / editar / eliminar, y los interruptores de
PPP › Secrets › PPP Authentication&Accounting (/ppp/aaa) y de RADIUS › Incoming (CoA).

Leer funciona en cualquier router con usuario API. Escribir solo en los routers autorizados por el administrador
(iw_ajustes 'escritura_routers', igual que el resto de escrituras de InventaWISP) y cada cambio queda en el log.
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
        return {"lista": lista, "aaa": aaa, "incoming": entrante, "version": ver}
    finally:
        api.cerrar()


def _volver(sid, ok="", error=""):
    q = ("ok=" + quote(ok)) if ok else ("error=" + quote(error))
    return RedirectResponse(f"/ajustes/freeradius/router/{sid}?modal=1&{q}", status_code=303)


@r.get("/ajustes/freeradius/router/{sid:int}")
def ver(request: Request, sid: int, editar: str = "", nuevo: int = 0):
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
    from . import radius
    return pagina(request, "radius_router.html", sv=sv, d=datos, err=err, puede=mikrotik.escritura_autorizada(sid), esp=radius.espejo_resumen(sid),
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
        return _volver(sid, error="Falta el secreto (o marca «Usar el secreto de InventaWISP»)")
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
    return _volver(sid, ok="Modo prueba desactivado: RADIUS vuelve a usar los datos de InventaWISP para este router")
