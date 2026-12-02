"""RADIUS (fase 1, docs/radius.md): InventaWISP escribe los usuarios en las tablas de FreeRADIUS y FreeRADIUS solo valida.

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

from .db import engine, filas, valor

GRUPO_MOROSO = "iw_moroso"


def ajuste(clave: str, defecto: str = "") -> str:
    return valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c=clave) or defecto


def _usuarios():
    return filas("SELECT s.id, s.idcliente, s.pppuser, s.ppppass, s.ip, s.nodo, p.velocidad, u.estado FROM tblservicios s "
                 "JOIN usuarios u ON u.id=s.idcliente LEFT JOIN perfiles p ON p.id=s.idperfil "
                 "WHERE s.pppuser<>'' AND u.estado<>'RETIRADO' ORDER BY s.id")


def sincronizar() -> dict:
    """Reescribe las tablas RADIUS desde clientes y servicios. Devuelve conteos."""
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
            nombre = {(14988, 8): "Mikrotik-Rate-Limit", (14988, 19): "Mikrotik-Address-List"}.get((vendor, vt), f"Vendor {vendor}/{vt}")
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
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(3)
    t0 = _t.time()
    try:
        s.sendto(paquete, ("radius", 1812))
        s.recvfrom(4096)
        return {"activo": True, "texto": f"Activo · responde en {(_t.time() - t0) * 1000:.0f} ms"}
    except OSError as e:
        return {"activo": False, "texto": f"No responde ({type(e).__name__})"}
    finally:
        s.close()


ACCIONES = ("reiniciar", "detener", "iniciar", "debug")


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


def leer_log(nombre: str = "radius.log", lineas: int = 400, filtro: str = "") -> list[str]:
    ruta = f"/radius-log/{'debug.log' if nombre == 'debug.log' else 'radius.log'}"
    try:
        with open(ruta, "rb") as f:
            f.seek(0, 2)
            tam = f.tell()
            f.seek(max(0, tam - 400_000))
            txt = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    if filtro:
        txt = [x for x in txt if filtro.lower() in x.lower()]
    return txt[-lineas:]
