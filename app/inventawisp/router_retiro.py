"""Retiro del usuario anterior de Inventa ISP en un router (Julio 23/12): después de «Reemplazar» queda desactivado DIAS días y,
si nadie intentó entrar con él, se elimina solo y se avisa.

Cada 15 minutos se lee el log del router y se acumulan los ingresos fallidos con ese nombre, porque algunos guardan solo unas
horas de log. No se elimina solo (se avisa para que lo decida el administrador) si:
- alguien intentó entrar con él: se indica desde dónde;
- hubo un hueco: la última línea leída ya no está en el log (se llenó o el router se reinició);
- el router no registra los ingresos fallidos. Se comprueba al empezar y antes de borrar con un intento propio de clave al azar.
Antes de borrar se vuelve a entrar con el usuario que Inventa ISP usa ahora.
"""
import json
import re
import secrets
from datetime import datetime, timedelta
from html import escape

from sqlalchemy import text

from . import crud, mikrotik
from .db import engine, fila, filas, una_vez

DIAS = 5
ACTIVOS = "('vigilando','en_uso','revisar')"  # los que se muestran en la pantalla


@una_vez
def _tabla():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_router_retiro (id INT AUTO_INCREMENT PRIMARY KEY, router VARCHAR(20) NOT NULL, "
                       "nombre VARCHAR(80) NOT NULL, uid VARCHAR(20) NOT NULL, desactivado DATETIME NOT NULL, vence DATETIME NOT NULL, "
                       "estado VARCHAR(12) NOT NULL DEFAULT 'vigilando', ultimo_id VARCHAR(20) NOT NULL DEFAULT '', ultimo_msg TEXT NOT NULL, "
                       "origenes TEXT NOT NULL, huecos INT NOT NULL DEFAULT 0, detalle VARCHAR(300) NOT NULL DEFAULT '', revisado DATETIME NULL, "
                       "KEY (estado)) DEFAULT CHARSET=utf8mb4"))


def _guardar(rid: int, **c) -> None:
    with engine.begin() as cx:
        cx.execute(text("UPDATE iw_router_retiro SET " + ", ".join(f"{k}=:{k}" for k in c) + " WHERE id=:id"), {**c, "id": rid})


# ---------------------------------------------------------------- log del router
def _log(api) -> list[tuple[str, str]]:
    return [(x[".id"], x.get("message", "")) for x in api.leer("/log/print", "=.proplist=.id,message") if x.get(".id")]


def _nuevas(lineas: list, ultimo: tuple[str, str]) -> tuple[list, bool]:
    """(líneas posteriores a la última leída, hubo hueco). La hora no se compara: RouterOS la escribe distinto al cambiar el día."""
    for n in range(len(lineas) - 1, -1, -1):
        if lineas[n] == ultimo:
            return lineas[n + 1:], False
    return lineas, True


def _origenes(lineas: list, nombre: str) -> list[str]:
    """Desde dónde se intentó entrar con ese usuario, según esas líneas."""
    pat = re.compile(rf"login failure for user {re.escape(nombre)}(?: from ([0-9A-Fa-f:.]+))?(?: via ([\w-]+))?\s*$")
    return [f"{m.group(2) or 'ingreso'} desde {m.group(1) or 'el propio router'}" for _, t in lineas if (m := pat.search(t))]


def _prueba(api, cx: dict, nombre: str) -> tuple[bool, list, list]:
    """Intento propio con una clave al azar para comprobar que el router lo registra. (lo registró, orígenes ajenos, log leído)."""
    antes = _log(api)
    try:
        mikrotik.Api(cx["host"], cx["puerto"], nombre, secrets.token_hex(16), cx["ssl"]).cerrar()
    except PermissionError:
        pass
    despues = _log(api)
    nuevas, hueco = _nuevas(despues, antes[-1]) if antes else (despues, False)
    o = _origenes(nuevas, nombre)
    propio = next((k for k in o if k.startswith("api")), None)
    return bool(propio) and not hueco, [k for k in o if k != propio], despues


# ---------------------------------------------------------------- inicio y consulta
def programar(api, x: dict, cx: dict, viejo: dict) -> str:
    """Empieza la cuenta de DIAS días. Devuelve el aviso para el administrador."""
    _tabla()
    ok, ajenos, lineas = _prueba(api, cx, viejo["nombre"])
    ahora = datetime.now().replace(microsecond=0)
    vence, ult = ahora + timedelta(days=DIAS), lineas[-1] if lineas else ("", "")
    detalle = "" if ok else "Este router no registra los ingresos fallidos en su log"
    with engine.begin() as c:
        c.execute(text(f"UPDATE iw_router_retiro SET estado='cancelado' WHERE router=:r AND nombre=:n AND estado IN {ACTIVOS}"),
                  {"r": x["clave"], "n": viejo["nombre"]})
        c.execute(text("INSERT INTO iw_router_retiro (router, nombre, uid, desactivado, vence, estado, ultimo_id, ultimo_msg, origenes, huecos, detalle, revisado) "
                       "VALUES (:r, :n, :u, :a, :v, :e, :i, :m, :o, :h, :d, :a)"),
                  {"r": x["clave"], "n": viejo["nombre"], "u": viejo["id"], "a": ahora, "v": vence, "e": "en_uso" if ajenos else "vigilando", "i": ult[0],
                   "m": ult[1], "o": json.dumps(sorted(set(ajenos))), "h": 0 if ok else 1, "d": detalle})
    if ajenos:
        return f"Alguien ya intentó entrar con {viejo['nombre']}: {', '.join(sorted(set(ajenos)))}. No se eliminará solo"
    if not ok:
        return f"{viejo['nombre']} quedó desactivado, pero este router no registra los ingresos fallidos: no se eliminará solo. Te avisaremos el {vence:%d/%m}"
    return f"{viejo['nombre']} se eliminará solo el {vence:%d/%m/%Y a las %H:%M} si nadie intenta entrar con él"


def pendientes(nombres: dict[str, str]) -> list[dict]:
    """Retiros en curso de esos routers ({clave: nombre}), para la pantalla."""
    _tabla()
    out = []
    for f in filas(f"SELECT * FROM iw_router_retiro WHERE estado IN {ACTIVOS} ORDER BY vence, id"):
        if f["router"] in nombres:
            o = json.loads(f["origenes"] or "[]")
            txt = ("Intentaron entrar: " + ", ".join(o) + ". No se elimina solo") if o else (
                f"{f['detalle']}. No se elimina solo: decídelo tú" if f["huecos"] else f"Se elimina solo el {f['vence']:%d/%m/%Y %H:%M} si nadie intenta entrar")
            out.append({"id": f["id"], "router": f["router"], "nodo": nombres[f["router"]], "nombre": f["nombre"], "desde": f"{f['desactivado']:%d/%m/%Y %H:%M}",
                        "texto": txt, "solo": not o and not f["huecos"], "revisado": f"{f['revisado']:%d/%m/%Y %H:%M}" if f["revisado"] else ""})
    return out


def cerrar(clave: str, nombre: str) -> None:
    """El administrador ya eliminó o activó ese usuario desde la pantalla."""
    _tabla()
    with engine.begin() as c:
        c.execute(text(f"UPDATE iw_router_retiro SET estado='cancelado', detalle='Resuelto desde la pantalla' WHERE router=:r AND nombre=:n AND estado IN {ACTIVOS}"),
                  {"r": clave, "n": nombre})


def cancelar(rid: int, claves: set[str]) -> dict | None:
    _tabla()
    f = fila(f"SELECT id, router, nombre FROM iw_router_retiro WHERE id=:i AND estado IN {ACTIVOS}", i=rid)
    if not f or f["router"] not in claves:
        return None
    _guardar(f["id"], estado="cancelado", detalle="Cancelado desde la pantalla")
    return f


# ---------------------------------------------------------------- vigilancia
def _avisar(titulo: str, detalle: str, bien: bool) -> None:
    """Campana y grupo de alertas de Telegram, como los avisos de router caído."""
    from . import respaldo
    with engine.begin() as c:
        c.execute(text("INSERT INTO noticenter (detalle, tipo, titulo, link, portal, idsoporte, idreporte, cliente) "
                       "VALUES (:d, :t, :ti, '/red/routers/usuarios', 0, 0, 0, 0)"), {"d": detalle, "t": 4 if bien else 0, "ti": titulo})
    crud.log(0, 0, f"{titulo}: {detalle}")
    try:
        cf = respaldo.conf()
        if cf["activo"] and cf["alertas"] and cf["token"]:
            for g in respaldo.grupos("alertas"):
                respaldo.tg_texto(f"{'🟢' if bien else '🟠'} <b>{escape(titulo)}</b>\n{escape(detalle)}", cf, g["chat_id"])
    except Exception:  # noqa: BLE001 - el aviso de la campana ya quedó
        pass


def vigilar() -> None:
    """Lo llama el reloj de respaldo.py cada 15 minutos. Un router que no responde se intenta en la siguiente vuelta."""
    from . import router_usuarios as ru
    _tabla()
    ps = filas(f"SELECT * FROM iw_router_retiro WHERE estado IN {ACTIVOS}")
    if not ps:
        return
    routers = {x["clave"]: x for x in ru.routers(None)}
    for f in ps:
        x = routers.get(f["router"])
        if not x or not x["lista"]:
            _guardar(f["id"], estado="cancelado", detalle="El router ya no está en Inventa ISP")
            continue
        try:
            api = ru._conectar(x)  # entra con el usuario que Inventa ISP usa ahora
            try:
                _revisar(api, x, f)
            finally:
                api.cerrar()
        except Exception:  # noqa: BLE001 - sin respuesta: no se decide nada
            continue


def _revisar(api, x: dict, f: dict) -> None:
    from . import router_usuarios as ru
    ahora, n = datetime.now().replace(microsecond=0), f["nombre"]
    usuarios = ru.leer(api, x)["usuarios"]
    u = next((u for u in usuarios if u["nombre"] == n), None)
    if not u or u["activo"] or u["id"] != f["uid"] or n in x["propios"] or n.casefold() == "admin":
        _guardar(f["id"], estado="cancelado", detalle="Ya no está en el router" if not u else "Se volvió a activar o a usar")
        return
    origenes, huecos, detalle = set(json.loads(f["origenes"] or "[]")), int(f["huecos"]), f["detalle"]
    lineas = _log(api)
    nuevas, hueco = _nuevas(lineas, (f["ultimo_id"], f["ultimo_msg"]))
    vistos = set(_origenes(nuevas, n))
    if hueco:
        huecos, detalle = huecos + 1, detalle or f"Hubo un momento sin poder leer el log (visto el {ahora:%d/%m %H:%M})"
    eliminar = ahora >= f["vence"] and f["estado"] == "vigilando" and not (origenes | vistos) and not huecos
    if eliminar:
        ok, ajenos, lineas = _prueba(api, ru._conexion(x), n)
        vistos |= set(ajenos)
        if not ok:
            huecos, detalle = huecos + 1, "El router dejó de registrar los ingresos fallidos en su log"
        eliminar = ok and not ajenos
    ult = lineas[-1] if lineas else ("", "")
    estado = f["estado"]
    if origenes | vistos:
        estado = "en_uso"
    elif huecos and ahora >= f["vence"]:
        estado = "revisar"
    _guardar(f["id"], origenes=json.dumps(sorted(origenes | vistos)), huecos=huecos, detalle=detalle, revisado=ahora, ultimo_id=ult[0], ultimo_msg=ult[1], estado=estado)
    if vistos - origenes:
        _avisar(f"Alguien intentó entrar a {x['nombre']} con {n}", f"{', '.join(sorted(vistos - origenes))}. Está desactivado y no se eliminará solo. "
                "Revisa qué programa o persona lo usa", False)
    elif estado == "revisar" and f["estado"] != "revisar":
        _avisar(f"Decide si eliminar {n} en {x['nombre']}", f"Pasaron {DIAS} días desactivado, pero no se eliminó solo. {detalle}", False)
    if not eliminar:
        return
    try:
        api.escribir_usuario("remove", n, id=u["id"])
    except OSError:  # se cortó sin respuesta: la siguiente vuelta ve cómo quedó
        return
    except RuntimeError as e:
        _guardar(f["id"], estado="revisar", huecos=1, detalle=f"El router no dejó eliminarlo: {e}"[:300])
        _avisar(f"No se pudo eliminar {n} en {x['nombre']}", str(e), False)
        return
    if any(w["nombre"] == n for w in ru.leer(api, x)["usuarios"]):
        return
    _guardar(f["id"], estado="eliminado", detalle="Eliminado solo al cumplirse el plazo")
    _avisar(f"Usuario {n} eliminado en {x['nombre']}", f"Estuvo {DIAS} días desactivado y nadie intentó entrar con él. Inventa ISP entra con {x['usuario']}", True)
