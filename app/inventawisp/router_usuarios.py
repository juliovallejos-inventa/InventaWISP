"""Gestión de Red › Routers › Usuarios de routers: crea, cambia o elimina el mismo usuario de MikroTik (System › Users) en
varios routers a la vez (Julio 23/12). Son los usuarios para entrar al router, no los PPPoE de los clientes.

Igual que Proteger: primero vista previa por router y solo se aplica esa misma vista previa cuando el administrador confirma.
La pantalla aplica router por router y se detiene en el primero que falle. Reglas que se comprueban aquí, en el servidor:
- «admin» no se elimina nunca.
- El usuario con el que Inventa ISP entra a cada router no se elimina, desactiva ni limita; solo se le cambia la contraseña, y
  en la misma operación se guarda en Inventa ISP después de comprobar que entra. Si no entra, se vuelve a la anterior.
- «Reemplazar» hace el relevo de ese usuario: crea el nuevo, comprueba que entra, lo guarda en Inventa ISP, vuelve a comprobar y
  recién entonces desactiva o elimina el anterior. Si algo falla antes de ese último paso, todo sigue con el anterior.
- Siempre queda otro usuario activo del grupo full, aparte del de Inventa ISP.
Para aplicar se pide además la clave con la que el administrador entra a Inventa ISP (Julio 23/12).
La contraseña no sale en la vista previa, en los registros ni en los errores. Solo para administradores.
"""
import hashlib
import hmac
import ipaddress
import json
import re
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from . import acceso, crud, mikrotik, router_retiro, seguridad
from .db import fila, filas
from .proteger import _error, _operador, _q
from .temas_usuarios import _es_admin

r = APIRouter()
GRUPOS = ("full", "write", "read")
CLAVE_MIN, CLAVE_MAX = 10, 64
OCULTA = "********"
ANTERIOR = ("plazo", "desactivar", "eliminar", "dejar")  # qué hacer con el usuario que Inventa ISP deja de usar
SOLO_ADMIN = "Solo un administrador puede ver o cambiar los usuarios de los routers"


class NoAplicable(Exception):
    """Motivo, para el operador, por el que no se hace el cambio en ese router."""


# ---------------------------------------------------------------- routers (de clientes y solo de respaldo)
def _host(ip: str) -> str:
    return (ip or "").split(":")[0].strip().lower()


def routers(op: dict | None) -> list[dict]:
    """Los routers que este operador puede administrar. clave: c:<server.id> o r:<iw_routers_respaldo.id>."""
    mikrotik.preparar()
    mikrotik.tabla_respaldo()
    out = [{"clave": f"c:{x['id']}", "id": int(x["id"]), "tipo": "c", "nombre": x["nodo"], "host": _host(x["ip"]), "usuario": x["usuario"] or "",
            "ssl": bool(x["usar_ssl"]), "lista": bool(x["clave"])}
           for x in filas("SELECT sv.id, sv.nodo, sv.ip, a.usuario, a.clave, a.usar_ssl FROM server sv "
                          "LEFT JOIN iw_router_api a ON a.server_id=sv.id ORDER BY sv.nodo")]
    out += [{"clave": f"r:{x['id']}", "id": int(x["id"]), "tipo": "r", "nombre": x["nombre"], "host": _host(x["ip"]), "usuario": x["usuario"] or "",
             "ssl": bool(x["usar_ssl"]), "lista": bool(x["clave"])}
            for x in filas("SELECT id, nombre, ip, usuario, clave, usar_ssl FROM iw_routers_respaldo ORDER BY nombre")]
    # usuarios con los que Inventa ISP entra a ese equipo, aunque esté registrado dos veces
    for x in out:
        x["propios"] = {y["usuario"] for y in out if y["host"] == x["host"] and y["usuario"]}
    ids = acceso.routers_de(op)
    return out if ids is None else [x for x in out if x["tipo"] == "c" and x["id"] in ids]


def _conectar(x: dict):
    return mikrotik.conectar(x["id"]) if x["tipo"] == "c" else mikrotik.conectar_respaldo(x["id"])


def _conexion(x: dict) -> dict:
    """Host, puerto, usuario, clave y ssl con los que Inventa ISP entra a ese router."""
    if x["tipo"] == "c":
        c = mikrotik.credenciales(x["id"])
        return {"host": x["host"], "puerto": c["puerto"], "usuario": c["usuario"], "clave": c["clave"], "ssl": c["ssl"]}
    f = fila("SELECT usuario, puerto, usar_ssl FROM iw_routers_respaldo WHERE id=:i", i=x["id"])
    return {"host": x["host"], "puerto": int(f["puerto"]), "usuario": f["usuario"], "clave": mikrotik.clave_respaldo(x["id"]), "ssl": bool(f["usar_ssl"])}


def _guardar_clave(x: dict, cx: dict, clave: str) -> None:
    """Inventa ISP entrará a ese router con cx["usuario"] y esa clave."""
    if x["tipo"] == "c":
        mikrotik.guardar_credenciales(x["id"], cx["usuario"], clave, cx["puerto"], cx["ssl"])
    else:
        mikrotik.guardar_respaldo(x["id"], {"usuario": cx["usuario"], "clave": clave})


def _entra(cx: dict, clave: str, intentos: int = 3) -> bool:
    """¿Se puede abrir una conexión nueva con esa clave? Si el router no responde se reintenta; clave rechazada = no."""
    for n in range(intentos):
        try:
            api = mikrotik.Api(cx["host"], cx["puerto"], cx["usuario"], clave, cx["ssl"])
            try:
                api.leer("/system/identity/print")
            finally:
                api.cerrar()
            return True
        except PermissionError:
            return False
        except Exception:  # noqa: BLE001 - sin respuesta
            if n < intentos - 1:
                time.sleep(1)
    return False


# ---------------------------------------------------------------- lectura
def leer(api, x: dict) -> dict:
    """Usuarios, grupos y sesiones abiertas del router. RouterOS nunca entrega las contraseñas."""
    usuarios = [{"id": u[".id"], "nombre": u.get("name", ""), "grupo": u.get("group", ""), "ip": u.get("address", ""),
                 "activo": u.get("disabled") != "true", "comentario": u.get("comment", ""), "ultimo": u.get("last-logged-in", "")}
                for u in api.leer("/user/print") if u.get(".id")]
    try:
        sesiones = [{"nombre": s.get("name", ""), "ip": s.get("address", ""), "via": s.get("via", "")} for s in api.leer("/user/active/print")]
    except RuntimeError:
        sesiones = []
    return {"usuarios": usuarios, "grupos": [g.get("name", "") for g in api.leer("/user/group/print") if g.get("name")],
            "sesiones": sesiones, "propios": x["propios"], "usuario": x["usuario"]}


# ---------------------------------------------------------------- lo que pide el formulario
def _redes(v: str) -> set:
    return {ipaddress.ip_network(p.strip(), strict=False) for p in (v or "").split(",") if p.strip()}


def pedido(f) -> dict:
    """Valida el formulario. NoAplicable con el motivo si algo falta."""
    accion, nombre, clave = str(f.get("accion") or ""), str(f.get("nombre") or "").strip(), str(f.get("clave") or "")
    p = {"accion": accion, "nombre": nombre, "clave": "", "grupo": "", "ip": None, "activo": None, "anterior": ""}
    if accion not in ("crear", "cambiar", "eliminar", "reemplazar"):
        raise NoAplicable("Elige qué quieres hacer")
    if not nombre:
        raise NoAplicable("Escribe el nombre del usuario")
    if accion == "eliminar":
        if nombre.casefold() == "admin":
            raise NoAplicable("El usuario admin no se puede eliminar")
        return p
    if accion in ("crear", "reemplazar") and not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9_.@-]{0,30}[A-Za-z0-9])?", nombre):
        raise NoAplicable("El nombre lleva solo letras sin tilde, números, punto, guion o @ (máximo 32), y empieza y termina con letra o número")
    if clave or accion != "cambiar":
        if not CLAVE_MIN <= len(clave) <= CLAVE_MAX or not re.fullmatch(r"[\x21-\x7e]+", clave):
            raise NoAplicable(f"La contraseña debe tener de {CLAVE_MIN} a {CLAVE_MAX} caracteres, sin espacios, tildes ni ñ")
        if nombre.casefold() in clave.casefold() and len(clave) < len(nombre) + 6:
            raise NoAplicable("La contraseña se parece demasiado al nombre del usuario")
        if clave != str(f.get("clave2") or ""):
            raise NoAplicable("Las dos contraseñas no son iguales")
        p["clave"] = clave
    if accion == "reemplazar":
        if nombre.casefold() == "admin":
            raise NoAplicable("Elige para Inventa ISP un usuario que no sea admin")
        p["anterior"] = str(f.get("anterior") or "")
        if p["anterior"] not in ANTERIOR:
            raise NoAplicable("Elige qué hacer con el usuario anterior")
        return {**p, "grupo": "full"}
    p["grupo"] = str(f.get("grupo") or "").strip()
    if accion == "crear" and not p["grupo"]:
        raise NoAplicable("Elige el grupo del usuario")
    modo = str(f.get("modo_ip") or "")  # '' = no cambiar (o cualquiera, al crear) · todas · solo
    if modo == "solo":
        try:
            redes = _redes(str(f.get("ip") or ""))
        except ValueError:
            raise NoAplicable("Una de las IP permitidas no es válida. Ejemplo: 10.240.0.0/24, 170.81.240.5") from None
        if not redes:
            raise NoAplicable("Escribe al menos una IP o red permitida")
        p["ip"] = ",".join(sorted(str(x) for x in redes))
    elif modo == "todas":
        p["ip"] = ""
    if accion == "cambiar":
        p["activo"] = {"si": True, "no": False}.get(str(f.get("estado") or ""))
        if not p["clave"] and not p["grupo"] and p["ip"] is None and p["activo"] is None:
            raise NoAplicable("No indicaste ningún cambio")
    return p


# ---------------------------------------------------------------- plan (sin tocar el router)
def _huella(x: dict, p: dict, plan: dict) -> str:
    """Ata la confirmación a esta vista previa, al estado del usuario en el router y a la contraseña escrita (con firma, no se puede deducir)."""
    datos = json.dumps([x["clave"], p, plan["lineas"], plan["actual"], plan.get("viejo")], sort_keys=True, default=str)
    return hmac.new(mikrotik._CLAVE, datos.encode(), hashlib.sha256).hexdigest()


def _cambios(u: dict, p: dict) -> dict:
    """Campos de RouterOS que hay que escribir para que el usuario quede como se pide (la contraseña siempre: no se puede leer)."""
    c = {}
    if p["grupo"] and p["grupo"] != u["grupo"]:
        c["group"] = p["grupo"]
    if p["ip"] is not None:
        try:
            igual = _redes(p["ip"]) == _redes(u["ip"])
        except ValueError:
            igual = False
        if not igual:
            c["address"] = p["ip"]
    if p["activo"] is not None and p["activo"] != u["activo"]:
        c["disabled"] = "no" if p["activo"] else "yes"
    if p["clave"]:
        c["password"] = p["clave"]
    return c


def planear(d: dict, p: dict) -> dict:
    """{estado, texto, lineas, avisos, campos, actual}. estado: hacer / nada (no hace falta) / no (bloqueado)."""
    nombre, accion = p["nombre"], p["accion"]
    u = next((x for x in d["usuarios"] if x["nombre"] == nombre), None)
    plan = {"estado": "hacer", "texto": "", "lineas": [], "avisos": [], "campos": {}, "actual": u, "propio": nombre in d["propios"]}

    def fin(estado: str, texto: str) -> dict:
        return {**plan, "estado": estado, "texto": texto}
    if p["grupo"] and p["grupo"] not in d["grupos"]:
        return fin("no", f"Este router no tiene el grupo {p['grupo']}")
    if accion == "reemplazar":
        return _planear_reemplazo(d, p, plan, fin)
    if accion == "crear":
        if u:
            return fin("nada", f"Ya existe (grupo {u['grupo']}): no se toca. Para modificarlo usa «Cambiar»")
        otro = next((x["nombre"] for x in d["usuarios"] if x["nombre"].casefold() == nombre.casefold()), "")
        if otro:
            return fin("no", f"Ya existe «{otro}», que solo se diferencia en mayúsculas")
        plan["campos"] = {"name": nombre, "group": p["grupo"], "password": p["clave"], **({"address": p["ip"]} if p["ip"] else {})}
        plan["lineas"] = ["/user add " + _texto(plan["campos"])]
        plan["texto"] = f"Se crea en el grupo {p['grupo']}"
        return plan
    if not u:
        return fin("nada", "Ese usuario no existe en este router")
    if accion == "eliminar" and nombre.casefold() == "admin":
        return fin("no", "El usuario admin no se puede eliminar")
    campos = {} if accion == "eliminar" else _cambios(u, p)
    if accion == "cambiar" and not campos:
        return fin("nada", "Ya está así")
    if plan["propio"] and (accion == "eliminar" or set(campos) - {"password"}):
        return fin("no", "Inventa ISP entra a este router con ese usuario: solo se le puede cambiar la contraseña. Para retirarlo usa «Reemplazar»")
    pierde = u["activo"] and u["grupo"] == "full" and (accion == "eliminar" or campos.get("disabled") == "yes" or "group" in campos)
    if pierde and not any(x["activo"] and x["grupo"] == "full" and x is not u and x["nombre"] not in d["propios"] for x in d["usuarios"]):
        return fin("no", "Es el único usuario activo del grupo full, aparte del de Inventa ISP. Primero crea otro para no quedarte sin acceso")
    abiertas = [s for s in d["sesiones"] if s["nombre"] == nombre]
    if abiertas and not plan["propio"]:
        plan["avisos"].append("Está en uso ahora: " + ", ".join(dict.fromkeys(f"{s['via'] or 'sesión'} {('desde ' + s['ip']) if s['ip'] else ''}".strip() for s in abiertas)))
    if accion == "eliminar":
        plan["lineas"] = [f"/user remove [find name={_q(nombre)}]"]
        plan["texto"] = f"Se elimina (grupo {u['grupo']})"
        return plan
    if campos.get("address"):
        fuera = list(dict.fromkeys(s["ip"] for s in abiertas if s["ip"] and not _dentro(s["ip"], campos["address"])))
        if fuera:
            plan["avisos"].append("Ya no podrá entrar desde " + ", ".join(fuera))
    if plan["propio"]:
        plan["avisos"].append("Es el usuario de Inventa ISP: la contraseña también se guarda en el sistema y se comprueba que entre")
    plan["campos"] = campos
    plan["lineas"] = [f"/user set [find name={_q(nombre)}] " + _texto(campos)]
    que = {"password": "contraseña nueva", "group": f"grupo {u['grupo']} pasa a {campos.get('group')}",
           "address": f"entra solo desde {campos.get('address')}" if campos.get("address") else "entra desde cualquier IP",
           "disabled": "se desactiva" if campos.get("disabled") == "yes" else "se activa"}
    plan["texto"] = "Cambia: " + "; ".join(que[k] for k in campos)
    return plan


def _planear_reemplazo(d: dict, p: dict, plan: dict, fin) -> dict:
    """Relevo del usuario de Inventa ISP. Si el nuevo ya existe en el router se usa ese, con la contraseña que se escribió."""
    nuevo, viejo, u = p["nombre"], next((x for x in d["usuarios"] if x["nombre"] == d["usuario"]), None), plan["actual"]
    if nuevo == d["usuario"]:
        return fin("nada", "Inventa ISP ya entra con ese usuario")
    if not viejo:
        return fin("no", f"No se encontró en el router el usuario {d['usuario']}, con el que entra Inventa ISP")
    if p["anterior"] in ("eliminar", "plazo") and viejo["nombre"].casefold() == "admin":
        return fin("no", "El usuario anterior es admin y no se puede eliminar. Elige desactivarlo o dejarlo")
    if u and not (u["activo"] and u["grupo"] == "full"):
        return fin("no", f"Ya existe {nuevo}, pero " + ("no es del grupo full" if u["activo"] else "está desactivado") + ". Corrígelo primero con «Cambiar»")
    if not u and any(x["nombre"].casefold() == nuevo.casefold() for x in d["usuarios"]):
        return fin("no", "Ya existe un usuario que solo se diferencia en mayúsculas")
    plan["viejo"] = viejo
    if u:
        plan["avisos"].append(f"{nuevo} ya existe: se usa con la contraseña que escribiste. Si no es la suya, no se cambia nada")
    else:  # hereda desde qué IP puede entrar el anterior
        plan["campos"] = {"name": nuevo, "group": "full", "password": p["clave"], **({"address": viejo["ip"]} if viejo["ip"] else {})}
        plan["lineas"].append("/user add " + _texto(plan["campos"]))
    plan["lineas"].append(f"# Inventa ISP comprueba que entra con {nuevo}, lo guarda y vuelve a comprobar")
    fin_viejo = {"desactivar": f"/user set [find name={_q(viejo['nombre'])}] disabled=yes", "eliminar": f"/user remove [find name={_q(viejo['nombre'])}]"}
    if p["anterior"] == "plazo":
        plan["lineas"] += [fin_viejo["desactivar"], f"# A los {router_retiro.DIAS} días, solo si nadie intentó entrar con {viejo['nombre']}:\n" + fin_viejo["eliminar"]]
    elif p["anterior"] in fin_viejo:
        plan["lineas"].append(fin_viejo[p["anterior"]])
    abiertas = list(dict.fromkeys(f"{s['via'] or 'sesión'} desde {s['ip']}" if s["ip"] else s["via"] for s in d["sesiones"] if s["nombre"] == viejo["nombre"]))
    if abiertas and p["anterior"] != "dejar":
        plan["avisos"].append(f"Sesiones abiertas con {viejo['nombre']}, contando la de Inventa ISP: " + ", ".join(abiertas)
                              + ". Si ves otra, otro programa o persona también lo usa")
    plan["texto"] = (f"Inventa ISP pasa de {viejo['nombre']} a {nuevo}; {viejo['nombre']} "
                     + {"plazo": f"se desactiva y se elimina solo a los {router_retiro.DIAS} días si nadie lo usa", "desactivar": "se desactiva", "eliminar": "se elimina", "dejar": "queda igual"}[p["anterior"]])
    return plan


def _dentro(ip: str, redes: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
        return any(a.version == n.version and a in n for n in _redes(redes))
    except ValueError:
        return True


def _texto(campos: dict) -> str:
    """Campos como en la terminal de RouterOS, con la contraseña oculta."""
    return " ".join(f'{k}="{OCULTA}"' if k == "password" else f"{k}={_q(v) if v else chr(34) * 2}" for k, v in campos.items())


# ---------------------------------------------------------------- escritura
def aplicar(api, x: dict, p: dict, plan: dict) -> str:
    """Hace el cambio y comprueba cómo quedó. Devuelve un aviso (o ''); RuntimeError con la explicación si falla."""
    u = plan["actual"]
    if p["accion"] == "reemplazar":
        return _reemplazar(api, x, p, plan)
    if plan["propio"] and p["accion"] == "cambiar":
        return _cambiar_propia(api, x, u, p["clave"])
    if p["accion"] == "crear":
        api.escribir_usuario("add", p["nombre"], **plan["campos"])
    elif p["accion"] == "eliminar":
        api.escribir_usuario("remove", p["nombre"], id=u["id"])
    else:
        api.escribir_usuario("set", p["nombre"], id=u["id"], **plan["campos"])
    try:
        despues = next((y for y in leer(api, x)["usuarios"] if y["nombre"] == p["nombre"]), None)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("El router aceptó el cambio, pero no se pudo volver a leer para comprobarlo. Pulsa «Leer de nuevo»") from e
    if p["accion"] == "eliminar":
        bien = despues is None
    else:
        bien = bool(despues) and not _cambios(despues, {"grupo": p["grupo"], "ip": p["ip"], "activo": p["activo"], "clave": ""})
    if not bien:
        raise RuntimeError("El router respondió bien, pero el usuario no quedó como se pidió. Revísalo en WinBox (System > Users)")
    return ""


def _cambiar_propia(api, x: dict, u: dict, nueva: str) -> str:
    """Cambia la contraseña del usuario con el que entra Inventa ISP: router y sistema quedan siempre con la misma.
    La respuesta del router puede perderse (puede cerrar la sesión), así que decide lo que entra de verdad con una conexión nueva."""
    cx = _conexion(x)
    vieja = cx["clave"]
    try:
        api.escribir_usuario("set", u["nombre"], id=u["id"], password=nueva)
    except (OSError, ConnectionError):
        pass
    # si el equipo está registrado dos veces, el usuario puede ser el del otro registro: se prueba con la conexión de ese
    cx_u = cx
    if u["nombre"] != cx["usuario"]:
        cx_u = _conexion(next(y for y in _mismo_equipo(x) if y["usuario"] == u["nombre"]))
        vieja = cx_u["clave"]
    fallo = "La contraseña nueva no entra"
    if _entra(cx_u, nueva):
        try:
            return _guardar_en_sistema(x, u["nombre"], nueva)
        except Exception as e:  # noqa: BLE001
            fallo = f"No se pudo guardar en Inventa ISP ({type(e).__name__})"
    if vieja != nueva and not _entra(cx_u, vieja):  # el router quedó con la nueva: se regresa por la conexión que haya
        try:
            api.escribir_usuario("set", u["nombre"], id=u["id"], password=vieja)
        except Exception:  # noqa: BLE001 - esa sesión se cerró: se prueba entrando con la nueva
            try:
                otra = mikrotik.Api(cx_u["host"], cx_u["puerto"], cx_u["usuario"], nueva, cx_u["ssl"])
                try:
                    otra.escribir_usuario("set", u["nombre"], id=u["id"], password=vieja)
                finally:
                    otra.cerrar()
            except Exception:  # noqa: BLE001 - se informa abajo
                pass
        if not _entra(cx_u, vieja):
            raise RuntimeError(f"{fallo} y no se pudo comprobar la anterior. Inventa ISP conserva la anterior: prueba la conexión del router y, "
                               "si no entra, escribe la contraseña en su ficha o corrígela en WinBox (System > Users)")
    raise RuntimeError(f"{fallo}. El router e Inventa ISP siguen con la anterior")


def _reemplazar(api, x: dict, p: dict, plan: dict) -> str:
    """Relevo: crear, probar, guardar, volver a probar y solo entonces retirar el anterior."""
    nuevo, viejo, clave = p["nombre"], plan["viejo"], p["clave"]
    # todos los registros de ese equipo que entran con el usuario anterior (el elegido va primero)
    registros = sorted((y for y in _mismo_equipo(x) if y["usuario"] == viejo["nombre"]), key=lambda y: y["clave"] != x["clave"])
    previos = [(y, _conexion(y)) for y in registros]
    crear, guardados = plan["actual"] is None, []

    def volver(motivo: str):
        """Deja Inventa ISP con el usuario anterior y quita el nuevo si lo creó este relevo."""
        queda = ""
        for y, cy in guardados:
            try:
                _guardar_clave(y, cy, cy["clave"])
            except Exception:  # noqa: BLE001
                queda += f". No se pudo volver a guardar {viejo['nombre']} en {y['nombre']}: revisa su usuario API"
        if crear and not queda:
            try:
                for w in leer(api, x)["usuarios"]:
                    if w["nombre"] == nuevo:
                        api.escribir_usuario("remove", nuevo, id=w["id"])
            except Exception:  # noqa: BLE001
                queda = f". No se pudo quitar {nuevo}: elimínalo desde aquí"
        raise RuntimeError(f"{motivo}. Inventa ISP sigue con {viejo['nombre']}, que no se tocó{queda}")

    if crear:
        try:
            api.escribir_usuario("add", nuevo, **plan["campos"])
        except Exception as e:  # noqa: BLE001
            volver(f"No se pudo crear {nuevo}: {e}")
    if not _entra({**previos[0][1], "usuario": nuevo}, clave):
        volver(f"Inventa ISP no pudo entrar con {nuevo}")
    sin_pasar = []
    try:
        for n, (y, cy) in enumerate(previos):
            cn = {**cy, "usuario": nuevo}
            if n and not _entra(cn, clave, 1):
                sin_pasar.append(y["nombre"])
                continue
            guardados.append((y, cy))
            _guardar_clave(y, cn, clave)
        otra = _conectar(x)  # con lo que quedó guardado, como entrará el sistema desde ahora
    except Exception as e:  # noqa: BLE001
        volver(f"No se pudo guardar o comprobar {nuevo} en Inventa ISP ({type(e).__name__})")
    try:
        if sin_pasar:
            return f"{viejo['nombre']} no se retiró: {', '.join(sin_pasar)} es el mismo equipo y todavía entra con él"
        if p["anterior"] == "dejar":
            return ""
        try:
            try:
                if p["anterior"] == "eliminar":
                    otra.escribir_usuario("remove", viejo["nombre"], id=viejo["id"])
                else:
                    otra.escribir_usuario("set", viejo["nombre"], id=viejo["id"], disabled="yes")
            except OSError:  # se cortó sin respuesta: se vuelve a entrar para ver cómo quedó
                otra = _conectar(x)
            w = next((w for w in leer(otra, x)["usuarios"] if w["nombre"] == viejo["nombre"]), None)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"Inventa ISP ya entra con {nuevo}, pero no se pudo retirar {viejo['nombre']}: {e}") from e
        if w and (p["anterior"] == "eliminar" or w["activo"]):
            raise RuntimeError(f"Inventa ISP ya entra con {nuevo}, pero {viejo['nombre']} sigue activo en el router. Retíralo desde aquí")
        if p["anterior"] == "plazo":
            try:
                return router_retiro.programar(otra, x, _conexion(x), viejo)
            except Exception:  # noqa: BLE001 - el relevo ya está hecho
                return f"{viejo['nombre']} quedó desactivado, pero no se pudo programar su eliminación: elimínalo desde aquí cuando quieras"
        return ""
    finally:
        otra.cerrar()


def _mismo_equipo(x: dict) -> list[dict]:
    return [y for y in routers(None) if y["host"] == x["host"] and y["lista"]]


def _guardar_en_sistema(x: dict, usuario: str, clave: str) -> str:
    """Guarda la clave en todos los registros de ese equipo que usan ese usuario. Los repetidos, solo si ahí también entra."""
    avisos = []
    for y in _mismo_equipo(x):
        if y["usuario"] != usuario:
            continue
        cx = _conexion(y)
        if y["clave"] == x["clave"] or _entra(cx, clave, 1):
            _guardar_clave(y, cx, clave)
            if y["clave"] != x["clave"]:
                avisos.append(f"También se actualizó en {y['nombre']}, que es el mismo equipo")
    return ". ".join(avisos)


# ---------------------------------------------------------------- pantalla
@r.get("/red/routers/usuarios")
def ventana(request: Request):
    from urllib.parse import quote

    from .main import pagina
    if not _es_admin(request):
        return RedirectResponse("/red/routers?error=" + quote(SOLO_ADMIN), status_code=303)
    lista = [{k: x[k] for k in ("clave", "tipo", "nombre", "host", "usuario", "ssl", "lista")} for x in routers(request.state.op)]
    return pagina(request, "router_usuarios.html", titulo="Usuarios de routers", lista=lista, sin_ssl=sum(not x["ssl"] for x in lista if x["lista"]),
                  grupos=GRUPOS, clave_min=CLAVE_MIN, dias=router_retiro.DIAS)


def _buscar(request: Request, clave: str) -> dict:
    x = next((x for x in routers(request.state.op) if x["clave"] == clave), None)
    if not x:
        raise NoAplicable("Router no encontrado")
    if not x["lista"]:
        raise NoAplicable("Inventa ISP no tiene usuario y contraseña API de este router")
    return x


def _vista(d: dict) -> dict:
    """Lo que se muestra de cada router: sus usuarios y cuál es el de Inventa ISP."""
    return {"grupos": d["grupos"], "usuarios": [{k: u[k] for k in ("nombre", "grupo", "ip", "activo", "comentario", "ultimo")}
                                                | {"propio": u["nombre"] in d["propios"]} for u in d["usuarios"]]}


@r.get("/red/routers/usuarios/leer.json")
def leer_json(request: Request, router: str = ""):
    if not _es_admin(request):
        return _error(SOLO_ADMIN)
    try:
        x = _buscar(request, router)
        api = _conectar(x)
        try:
            return JSONResponse({"ok": True, **_vista(leer(api, x))})
        finally:
            api.cerrar()
    except NoAplicable as e:
        return _error(str(e))
    except Exception as e:  # noqa: BLE001
        return _error(f"No se pudo leer: {e}")


@r.post("/red/routers/usuarios/aplicar.json")
async def aplicar_json(request: Request):
    """Un solo router. Sin huella: vista previa. Con la huella de la vista previa: aplica, solo si nada cambió."""
    from starlette.concurrency import run_in_threadpool
    f = await request.form()
    return await run_in_threadpool(_aplicar, request, f)


def _confirma(request: Request, clave: str) -> bool:
    """¿Es la clave con la que entra a Inventa ISP quien está usando la pantalla? En «Ver como», la del administrador real."""
    from .accesos import viendo_como
    op = viendo_como(request) or request.state.op
    l = fila("SELECT username FROM login WHERE id=:i", i=int(op["id"]))
    q = seguridad.autenticar(l["username"], clave) if l and clave else None
    return bool(q) and int(q["id"]) == int(op["id"])


@r.get("/red/routers/usuarios/retiros.json")
def retiros_json(request: Request):
    if not _es_admin(request):
        return _error(SOLO_ADMIN)
    return JSONResponse({"ok": True, "retiros": router_retiro.pendientes({x["clave"]: x["nombre"] for x in routers(request.state.op)})})


@r.post("/red/routers/usuarios/cancelar.json")
async def cancelar_json(request: Request):
    """El usuario desactivado ya no se elimina solo. No toca el router."""
    from starlette.concurrency import run_in_threadpool
    f = await request.form()

    def hacer():
        if not _es_admin(request):
            return _error(SOLO_ADMIN)
        rs = {x["clave"]: x["nombre"] for x in routers(request.state.op)}
        n = str(f.get("id") or "")
        x = router_retiro.cancelar(int(n), set(rs)) if n.isdigit() else None
        if not x:
            return _error("Ese retiro ya no está pendiente")
        crud.log(0, _operador(request), f"Usuarios de routers · {rs[x['router']]}: {x['nombre']} ya no se eliminará solo")
        return JSONResponse({"ok": True})
    return await run_in_threadpool(hacer)


def _aplicar(request: Request, f):
    if not _es_admin(request):
        return _error(SOLO_ADMIN)
    huella = str(f.get("huella") or "")
    if huella and not _confirma(request, str(f.get("confirma") or "")):
        crud.log(0, _operador(request), "Usuarios de routers: clave de confirmación incorrecta, no se aplicó nada")
        return _error("Tu clave de Inventa ISP no es correcta. No se cambió nada", clave_mal=True)
    try:
        p = pedido(f)
        x = _buscar(request, str(f.get("router") or ""))
    except NoAplicable as e:
        return _error(str(e))
    try:
        api = _conectar(x)
    except Exception as e:  # noqa: BLE001
        return _error(f"No se pudo conectar: {e}")
    try:
        try:
            plan = planear(leer(api, x), p)
        except Exception as e:  # noqa: BLE001
            return _error(f"No se pudo leer: {e}")
        previa = {k: plan[k] for k in ("estado", "texto", "lineas", "avisos")}
        previa["huella"] = _huella(x, p, plan) if plan["estado"] == "hacer" else ""
        if not huella:
            return JSONResponse({"ok": True, **previa})
        if not hmac.compare_digest(huella, previa["huella"]):
            return _error("El usuario cambió en el router desde la vista previa y no se aplicó nada. Haz la vista previa otra vez")
        registro = f"Usuarios de routers · {x['nombre']}: {p["accion"]} usuario {p['nombre']}"
        detalle = f" ({plan['texto']})" if p["accion"] != "eliminar" else ""
        try:
            aviso = aplicar(api, x, p, plan)
        except Exception as e:  # noqa: BLE001
            crud.log(0, _operador(request), f"{registro}: falló ({e})")
            return _error(str(e))
    finally:
        api.cerrar()
    crud.log(0, _operador(request), f"{registro}: hecho{detalle}")
    if p["accion"] == "eliminar" or p["activo"]:
        router_retiro.cerrar(x["clave"], p["nombre"])
    hecho = {"reemplazar": f"Inventa ISP ya entra con {p['nombre']} y se comprobó la conexión", "crear": "Usuario creado", "cambiar": "Usuario cambiado", "eliminar": "Usuario eliminado"}[p["accion"]]
    if plan["propio"]:
        hecho = "Contraseña cambiada en el router y en Inventa ISP. La conexión nueva entra bien"
    return JSONResponse({"ok": True, "aplicado": True, "salida": hecho + (f". {aviso}" if aviso else "")})
