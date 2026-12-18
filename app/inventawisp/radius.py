"""RADIUS (fase 1, docs/radius.md): Inventa ISP escribe los usuarios en las tablas de FreeRADIUS y FreeRADIUS solo valida.

- radcheck      : usuario PPPoE + Cleartext-Password (de tblservicios.pppuser / ppppass), clientes no retirados.
- radreply      : Mikrotik-Rate-Limit (velocidad del plan) y Framed-IP-Address (IP fija del servicio, si tiene).
- radusergroup  : los clientes SUSPENDIDOS van al grupo «iw_moroso».
- radgroupreply : iw_moroso -> Mikrotik-Address-List = lista de morosos (Ajustes › Freeradius), para el corte.
- nas           : un registro por router (tabla server) con el secreto RADIUS_SECRET del .env.

sincronizar() reconstruye todo en una transacción (son datos derivados: la verdad está en clientes/servicios).
probar() hace un Access-Request PAP real contra el contenedor «radius» (RFC 2865), sin librerías externas.
"""
import hashlib
import os
import secrets
import socket
import struct

from sqlalchemy import text

from .db import engine, fila, filas, valor, una_vez

GRUPO_MOROSO = "iw_moroso"


def ajuste(clave: str, defecto: str = "") -> str:
    return valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c=clave) or defecto


def _usuarios():
    return filas("SELECT s.id, s.idcliente, s.pppuser, s.ppppass, s.ip, s.nodo, p.velocidad, u.estado FROM tblservicios s "
                 "JOIN usuarios u ON u.id=s.idcliente LEFT JOIN perfiles p ON p.id=s.idperfil "
                 "WHERE s.pppuser<>'' AND u.estado<>'RETIRADO' ORDER BY s.id")


# ---------------------------------------------------------------- modo prueba: espejo de un router
def _tabla_espejo():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_radius_espejo (router INT NOT NULL, username VARCHAR(64) NOT NULL, "
                       "password VARCHAR(128) NOT NULL DEFAULT '', perfil VARCHAR(64) NOT NULL DEFAULT '', ip VARCHAR(45) NOT NULL DEFAULT '', "
                       "rate VARCHAR(120) NOT NULL DEFAULT '', actualizado DATETIME DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (router, username))"))


def routers_prueba() -> list[int]:
    return [int(x) for x in ajuste("radius_prueba_routers").split(",") if x.strip().isdigit()]


def importar_router(sid: int) -> dict:
    """Modo prueba: copia los secrets PPP del router (usuario, clave, perfil, IP) y la velocidad de cada perfil
    (rate-limit del perfil; si no tiene, la del plan en Inventa ISP) para que RADIUS responda EXACTAMENTE lo que hoy
    hace el router. Solo lee el router; no cambia nada en él."""
    from . import mikrotik
    _tabla_espejo()
    api = mikrotik.conectar(sid)
    try:
        sec = api.leer("/ppp/secret/print", "=.proplist=name,password,profile,remote-address,disabled")
        prof = {p_.get("name"): p_.get("rate-limit", "") for p_ in api.leer("/ppp/profile/print", "=.proplist=name,rate-limit")}
    finally:
        api.cerrar()
    plan = {x["pppuser"]: (x["velocidad"] or "") for x in filas("SELECT s.pppuser, p.velocidad FROM tblservicios s "
                                                              "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.pppuser<>''")}
    filas_ = []
    for x in sec:
        if x.get("disabled") == "true" or not x.get("name"):
            continue
        perfil = x.get("profile", "")
        filas_.append({"r": sid, "u": x["name"][:64], "p": x.get("password", ""), "f": perfil[:64], "i": x.get("remote-address", "")[:45],
                       "v": (prof.get(perfil) or plan.get(x["name"]) or "")[:120]})
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_radius_espejo WHERE router=:r"), {"r": sid})
        if filas_:
            c.execute(text("INSERT INTO iw_radius_espejo (router, username, password, perfil, ip, rate) VALUES (:r, :u, :p, :f, :i, :v)"), filas_)
    lista = set(routers_prueba()) | {sid}
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('radius_prueba_routers', :v)"), {"v": ",".join(map(str, sorted(lista)))})
    x = sincronizar()
    return {"usuarios": len(filas_), "sin_velocidad": sum(1 for f_ in filas_ if not f_["v"]), **{f"sync_{k}": v for k, v in x.items()}}


def quitar_prueba(sid: int):
    _tabla_espejo()
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_radius_espejo WHERE router=:r"), {"r": sid})
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('radius_prueba_routers', :v)"),
                  {"v": ",".join(str(x) for x in routers_prueba() if x != sid)})
    return sincronizar()


def espejo_resumen(sid: int) -> dict:
    _tabla_espejo()
    x = fila("SELECT COUNT(*) n, MAX(actualizado) ult FROM iw_radius_espejo WHERE router=:r", r=sid) or {}
    return {"activo": sid in routers_prueba(), "n": int(x.get("n") or 0), "ultima": x.get("ult")}


@una_vez
def preparar_tablas():
    """radpostauth de MikroWISP no guarda el router: se agrega la columna (se repite tras cada resincronización)."""
    with engine.begin() as c:
        c.execute(text("ALTER TABLE radpostauth ADD COLUMN IF NOT EXISTS nasipaddress VARCHAR(45) NOT NULL DEFAULT ''"))


def sincronizar() -> dict:
    """Reescribe las tablas RADIUS desde clientes y servicios. Devuelve conteos."""
    preparar_tablas()
    us = _usuarios()
    vistos, chk, rep, grp = set(), [], [], []
    for u in us:
        n = (u["pppuser"] or "").strip()
        if not n or n in vistos:  # usuario repetido: vale el primero (se reporta en duplicados)
            continue
        vistos.add(n)
        chk.append({"u": n, "a": "Cleartext-Password", "o": ":=", "v": u["ppppass"] or ""})
        if (u["velocidad"] or "").strip():
            rep.append({"u": n, "a": "Mikrotik-Rate-Limit", "o": ":=", "v": u["velocidad"].strip()})
        ip = (u["ip"] or "").strip()
        if ip and ip.count(".") == 3:
            rep.append({"u": n, "a": "Framed-IP-Address", "o": ":=", "v": ip})
        if u["estado"] == "SUSPENDIDO":
            grp.append({"u": n, "g": GRUPO_MOROSO})
    # modo prueba: los usuarios de los routers espejados responden lo mismo que hoy configura ese router
    prueba = routers_prueba()
    if prueba:
        _tabla_espejo()
        esp = filas(f"SELECT username, password, perfil, ip, rate FROM iw_radius_espejo WHERE router IN ({','.join(map(str, prueba))})")
        nombres = {e["username"] for e in esp}
        chk = [x for x in chk if x["u"] not in nombres]
        rep = [x for x in rep if x["u"] not in nombres]
        for e in esp:
            chk.append({"u": e["username"], "a": "Cleartext-Password", "o": ":=", "v": e["password"]})
            if e["perfil"]:
                rep.append({"u": e["username"], "a": "Mikrotik-Group", "o": ":=", "v": e["perfil"]})
            if e["rate"]:
                rep.append({"u": e["username"], "a": "Mikrotik-Rate-Limit", "o": ":=", "v": e["rate"]})
            if e["ip"] and e["ip"].count(".") == 3:
                rep.append({"u": e["username"], "a": "Framed-IP-Address", "o": ":=", "v": e["ip"]})
    lista = ajuste("radius_lista_morosos", "morosos")
    secreto = os.environ.get("RADIUS_SECRET", "")
    routers = filas("SELECT id, nodo, ip FROM server WHERE ip<>'' ORDER BY id")
    with engine.begin() as c:
        for t in ("radcheck", "radreply", "radusergroup"):
            c.execute(text(f"DELETE FROM {t}"))
        c.execute(text("DELETE FROM radgroupreply WHERE groupname=:g"), {"g": GRUPO_MOROSO})
        if chk:
            c.execute(text("INSERT INTO radcheck (username, attribute, op, value) VALUES (:u, :a, :o, :v)"), chk)
        if rep:
            c.execute(text("INSERT INTO radreply (username, attribute, op, value) VALUES (:u, :a, :o, :v)"), rep)
        if grp:
            c.execute(text("INSERT INTO radusergroup (username, groupname, priority) VALUES (:u, :g, 1)"), grp)
        c.execute(text("INSERT INTO radgroupreply (groupname, attribute, op, value) VALUES (:g, 'Mikrotik-Address-List', ':=', :v)"),
                  {"g": GRUPO_MOROSO, "v": lista})
        if secreto:
            c.execute(text("DELETE FROM nas"))
            for r_ in routers:
                c.execute(text("INSERT INTO nas (idserver, nasname, shortname, type, secret, description) "
                               "VALUES (:i, :n, :s, 'other', :k, 'InventaWISP')"),
                          {"i": r_["id"], "n": r_["ip"].split(":")[0], "s": (r_["nodo"] or "")[:80], "k": secreto})
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('radius_ultima_sync', NOW())"))
    duplicados = len([1 for u in us if (u["pppuser"] or "").strip()]) - len(vistos)
    return {"usuarios": len(chk), "atributos": len(rep), "morosos": len(grp), "routers": len(routers) if secreto else 0,
            "duplicados": duplicados}


def resumen() -> dict:
    q = lambda s: valor(s) or 0  # noqa: E731
    return {"usuarios": q("SELECT COUNT(*) FROM radcheck"), "atributos": q("SELECT COUNT(*) FROM radreply"),
            "morosos": q(f"SELECT COUNT(*) FROM radusergroup WHERE groupname='{GRUPO_MOROSO}'"), "nas": q("SELECT COUNT(*) FROM nas"),
            "ultima": ajuste("radius_ultima_sync"), "lista": ajuste("radius_lista_morosos", "morosos"),
            "secreto": bool(os.environ.get("RADIUS_SECRET"))}


# ---------------------------------------------------------------- prueba real (Access-Request PAP)
def _pap(clave: bytes, secreto: bytes, autenticador: bytes) -> bytes:
    clave = clave + b"\x00" * (-len(clave) % 16 or (16 if not clave else 0))
    out, prev = b"", autenticador
    for i in range(0, len(clave), 16):
        b = hashlib.md5(secreto + prev).digest()
        bloque = bytes(x ^ y for x, y in zip(clave[i:i + 16], b))
        out += bloque
        prev = bloque
    return out


def _atributo(tipo: int, valor_: bytes) -> bytes:
    return struct.pack("BB", tipo, len(valor_) + 2) + valor_


def probar(usuario: str, clave: str, host: str = "radius", puerto: int = 1812) -> dict:
    """Envía un Access-Request y devuelve Accept/Reject y los atributos de respuesta (texto legible)."""
    secreto = os.environ.get("RADIUS_SECRET", "").encode()
    if not secreto:
        return {"ok": False, "texto": "Falta RADIUS_SECRET en el .env del servidor"}
    ident, autent = secrets.randbelow(256), secrets.token_bytes(16)
    attrs = _atributo(1, usuario.encode()) + _atributo(2, _pap(clave.encode(), secreto, autent)) + \
        _atributo(4, socket.inet_aton("127.0.0.1")) + _atributo(61, struct.pack("!I", 15))  # NAS-IP, NAS-Port-Type=Ethernet
    attrs += _atributo(80, b"\x00" * 16)  # Message-Authenticator (protección BlastRADIUS), se firma abajo
    paquete = struct.pack("!BBH16s", 1, ident, 20 + len(attrs), autent) + attrs
    import hmac
    firma = hmac.new(secreto, paquete, hashlib.md5).digest()
    paquete = paquete[:-16] + firma
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(4)
    try:
        s.sendto(paquete, (host, puerto))
        data, _ = s.recvfrom(4096)
    except OSError as e:
        return {"ok": False, "texto": f"El servidor RADIUS no respondió ({type(e).__name__}). ¿Está levantado el contenedor?"}
    finally:
        s.close()
    codigo = data[0]
    nombres = {2: "Access-Accept", 3: "Access-Reject"}
    resp, i = [], 20
    while i + 2 <= len(data):
        t, ln = data[i], data[i + 1]
        v = data[i + 2:i + ln]
        if t == 26 and len(v) > 6:  # Vendor-Specific
            vendor, vt = struct.unpack("!I", v[:4])[0], v[4]
            nombre = {(14988, 8): "Mikrotik-Rate-Limit", (14988, 19): "Mikrotik-Address-List", (14988, 3): "Mikrotik-Group"}.get((vendor, vt), f"Vendor {vendor}/{vt}")
            resp.append(f"{nombre} = {v[6:].decode(errors='replace')}")
        elif t == 8:
            resp.append(f"Framed-IP-Address = {socket.inet_ntoa(v)}")
        elif t == 18:
            resp.append(f"Reply-Message = {v.decode(errors='replace')}")
        i += max(ln, 2)
    return {"ok": codigo == 2, "texto": nombres.get(codigo, f"Código {codigo}"), "atributos": resp}


def estado() -> dict:
    """¿Responde FreeRADIUS? Envía Status-Server (RFC 5997), que no deja rastro en los intentos de autenticación."""
    import hmac
    import time as _t
    secreto = os.environ.get("RADIUS_SECRET", "").encode()
    if not secreto:
        return {"activo": False, "texto": "Sin RADIUS_SECRET en el .env"}
    autent = secrets.token_bytes(16)
    attrs = _atributo(80, b"\x00" * 16)
    paquete = struct.pack("!BBH16s", 12, secrets.randbelow(256), 20 + len(attrs), autent) + attrs
    paquete = paquete[:-16] + hmac.new(secreto, paquete, hashlib.md5).digest()
    # Si el contenedor está apagado el nombre «radius» no existe y la búsqueda DNS tardaba ~5 s: se resuelve aparte con
    # tiempo corto, así Ajustes › Freeradius abre al instante aunque el servicio esté detenido.
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as _TO
    ex = ThreadPoolExecutor(1)
    try:
        ip = ex.submit(socket.gethostbyname, "radius").result(timeout=0.3)  # encendido responde en milisegundos
    except (_TO, OSError):
        return {"activo": False, "texto": "Detenido (el servicio RADIUS no está encendido)"}
    finally:
        ex.shutdown(wait=False)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(2)
    t0 = _t.time()
    try:
        s.sendto(paquete, (ip, 1812))
        s.recvfrom(4096)
        return {"activo": True, "texto": f"Activo · responde en {(_t.time() - t0) * 1000:.0f} ms"}
    except OSError as e:
        return {"activo": False, "texto": f"No responde ({type(e).__name__})"}
    finally:
        s.close()


ACCIONES = ("reiniciar", "detener", "iniciar", "debug", "firewall")


def pedir(accion: str) -> bool:
    """Deja el pedido para el servidor (systemd inventawisp-radius.path ejecuta deploy/radius-control.sh)."""
    import json
    if accion not in ACCIONES or not os.path.isdir("/actualizaciones"):
        return False
    with open("/actualizaciones/radius.json", "w") as f:
        json.dump({"accion": accion}, f)
    return True


def ultima_accion() -> dict:
    import json
    try:
        return json.load(open("/actualizaciones/radius_estado.json"))
    except (OSError, ValueError):
        return {}


RUIDO = ("adding new socket", "shutting down socket")  # chequeos de vida (Netwatch) y del panel: no son errores


def leer_log(nombre: str = "radius.log", lineas: int = 400, filtro: str = "", chequeos: bool = False, todo: bool = False) -> list[str]:
    ruta = f"/radius-log/{'debug.log' if nombre == 'debug.log' else 'radius.log'}"
    try:
        with open(ruta, "rb") as f:
            f.seek(0, 2)
            tam = f.tell()
            f.seek(0 if todo else max(0, tam - 400_000))
            txt = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    if not chequeos:
        txt = [x for x in txt if not any(r_ in x for r_ in RUIDO)]
    if filtro:
        txt = [x for x in txt if filtro.lower() in x.lower()]
    return txt if todo else txt[-lineas:]


def guardar_permitidos(texto: str) -> list[str]:
    """IPs de routers que pueden llegar a RADIUS (1812/1813 udp). Se guarda en iw_ajustes y en el archivo que lee
    el firewall del servidor; luego se pide aplicar."""
    import re
    ips = [x for x in re.split(r"[\s,;]+", texto or "") if re.fullmatch(r"\d+\.\d+\.\d+\.\d+(/\d+)?", x)]
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('radius_permitidos', :v)"), {"v": ",".join(ips)})
    if os.path.isdir("/actualizaciones"):
        with open("/actualizaciones/radius_permitidos.txt", "w") as f:
            f.write("\n".join(ips) + "\n")
        pedir("firewall")
    return ips


# ---------------------------------------------------------------- corte en línea (Disconnect-Request, RFC 5176)
def desconectar(nas_ip: str, usuario: str, sesion: str = "", puerto: int = 3799) -> dict:
    """Pide al router que corte la sesión PPP del usuario; al reconectar, RADIUS le da su estado nuevo
    (moroso o activo). El router debe tener RADIUS › Incoming aceptado (Reparar lo activa)."""
    import hmac
    secreto = os.environ.get("RADIUS_SECRET", "").encode()
    if not secreto or not nas_ip:
        return {"ok": False, "texto": "sin secreto o sin router"}
    attrs = _atributo(1, usuario.encode())
    if sesion:
        attrs += _atributo(44, sesion.encode())
    attrs += _atributo(80, b"\x00" * 16)
    ident = secrets.randbelow(256)
    cab = struct.pack("!BBH", 40, ident, 20 + len(attrs))
    cero = cab + b"\x00" * 16 + attrs
    ma = hmac.new(secreto, cero, hashlib.md5).digest()
    attrs = attrs[:-16] + ma
    autent = hashlib.md5(cab + b"\x00" * 16 + attrs + secreto).digest()
    paquete = cab + autent + attrs
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    try:
        s.sendto(paquete, (nas_ip.split(":")[0], puerto))
        data, _ = s.recvfrom(4096)
        return {"ok": data[0] == 41, "texto": {41: "Disconnect-ACK", 42: "Disconnect-NAK"}.get(data[0], f"código {data[0]}")}
    except OSError as e:
        return {"ok": False, "texto": f"el router no respondió ({type(e).__name__})"}
    finally:
        s.close()


def reiniciar_sesion(idserver, nas_ip: str, usuario: str, sesion: str = "") -> dict:
    """Corta la sesión PPP abierta para que reconecte con el estado nuevo: por la API del router (si Inventa ISP tiene
    escritura autorizada en ese router) y, si no, con Disconnect-Request de RADIUS."""
    from . import mikrotik
    if idserver and mikrotik.escritura_autorizada(int(idserver)):
        try:
            api = mikrotik.conectar(int(idserver))
            try:
                n = 0
                for a in api.leer("/ppp/active/print", "=.proplist=.id,name"):
                    if a.get("name") == usuario:
                        r_ = api._cmd(["/ppp/active/remove", f"=.id={a['.id']}"], validar=False)
                        if not any(t == "!trap" for t, _ in r_):
                            n += 1
                return {"ok": True, "texto": "sesión reiniciada en el router" if n else "sin sesión en el router"}
            finally:
                api.cerrar()
        except Exception as e:  # noqa: BLE001
            pass
    return desconectar(nas_ip, usuario, sesion)


def cliente_cambio(cid: int) -> list[str]:
    """Después de suspender o activar a un cliente: actualiza su grupo «moroso» en RADIUS y corta sus sesiones abiertas
    por RADIUS para que reconecten con el estado nuevo. Los clientes con secret local no se tocan."""
    from . import crud
    u = fila("SELECT estado FROM usuarios WHERE id=:i", i=cid)
    if not u:
        return []
    nombres = [x["pppuser"] for x in filas("SELECT pppuser FROM tblservicios WHERE idcliente=:i AND pppuser<>''", i=cid)]
    if not nombres:
        return []
    p = {f"n{i}": n for i, n in enumerate(nombres)}
    lista = ",".join(f":n{i}" for i in range(len(nombres)))
    with engine.begin() as c:
        c.execute(text(f"DELETE FROM radusergroup WHERE groupname=:g AND username IN ({lista})"), {"g": GRUPO_MOROSO, **p})
        if u["estado"] == "SUSPENDIDO":
            c.execute(text("INSERT INTO radusergroup (username, groupname, priority) VALUES (:u, :g, 1)"),
                      [{"u": n, "g": GRUPO_MOROSO} for n in nombres])
    hechos = []
    if ajuste("radius_reiniciar_sesiones") != "on":  # pedido de Julio 2026-12-03: no escribir en los routers todavía
        return hechos
    for ses in filas(f"SELECT a.username, a.nasipaddress, a.acctsessionid, n.idserver FROM radacct a LEFT JOIN nas n ON n.nasname=a.nasipaddress "
                     f"WHERE a.acctstoptime IS NULL AND a.username IN ({lista})", **p):
        if any(h.startswith(ses["username"] + ":") for h in hechos):
            continue  # sesiones viejas sin cierre en radacct: se reinicia una sola vez por usuario
        r_ = reiniciar_sesion(ses["idserver"], ses["nasipaddress"], ses["username"], ses["acctsessionid"] or "")
        hechos.append(f"{ses['username']}: {r_['texto']}")
    if hechos:
        crud.log(cid, 0, f"RADIUS: sesión reiniciada por cambio a {u['estado']} ({'; '.join(hechos)})")
    return hechos


def cliente_cambio_async(cid: int):
    import threading

    def _x():
        try:
            cliente_cambio(int(cid))
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=_x, daemon=True).start()
