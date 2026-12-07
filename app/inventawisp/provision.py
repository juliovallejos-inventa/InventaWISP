"""Aprovisionamiento en el MikroTik de los clientes creados en InventaWISP (PPPoE como MikroWISP).

Solo actúa en routers listados en iw_ajustes 'aprovisionar_routers' (ids separados por coma) y SOLO sobre objetos
que creó InventaWISP (registro en iw_mk_objetos). Los clientes que maneja MikroWISP no se tocan.
- Alta: /ppp/secret (name=pppuser, password, profile=perfiles.profile, remote-address=ip, comment).
- Cambio de plan / IP: /ppp/secret set + corta la sesión activa para que reconecte con el nuevo perfil.
- Suspender / activar: IP en la lista 'morosos' (como MikroWISP en Cayaltí).
- Baja: borra el secret y su entrada en 'morosos'.
Cada función devuelve un texto corto para el log del cliente.
"""
from sqlalchemy import text

from . import mikrotik as mk
from .db import engine, fila, filas, valor

LISTA_CORTE = "morosos"
_TABLA = False


def _tabla():
    global _TABLA
    if not _TABLA:
        with engine.begin() as c:
            c.execute(text("CREATE TABLE IF NOT EXISTS iw_mk_objetos (servicio_id INT PRIMARY KEY, router INT NOT NULL, pppuser VARCHAR(120) NOT NULL, "
                           "ip VARCHAR(45) NOT NULL DEFAULT '', creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))
        _TABLA = True


def habilitado(router: int) -> bool:
    v = valor("SELECT valor FROM iw_ajustes WHERE clave='aprovisionar_routers'") or ""
    return str(int(router or 0)) in [x.strip() for x in v.split(",") if x.strip()]


def _cmd(api, palabras):
    r = api._cmd(palabras, validar=False)
    for t, a in r:
        if t == "!trap":
            raise RuntimeError(a.get("message", "Error del router"))
    return r


def _servicio(sid: int):
    return fila("SELECT s.id, s.idcliente, s.nodo, s.pppuser, s.ppppass, s.ip, p.profile, p.plan, u.nombre, u.estado "
                "FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.id=:i", i=sid)


def _registro(sid: int):
    _tabla()
    return fila("SELECT * FROM iw_mk_objetos WHERE servicio_id=:i", i=sid)


def alta(sid: int) -> str:
    _tabla()
    s = _servicio(sid)
    if not s:
        return ""
    if not habilitado(s["nodo"]):
        rt = valor("SELECT nodo FROM server WHERE id=:i", i=int(s["nodo"] or 0)) or f"Nº {s['nodo']}"
        return (f"MikroTik: el router {rt} no tiene alta automática; el usuario PPPoE {s['pppuser']} NO se creó en el router "
                "(créalo a mano o pide que se active ese router)")
    if not s["profile"]:
        return f"MikroTik: el plan {s['plan']} no tiene perfil PPP; el usuario PPPoE {s['pppuser']} NO se creó en el router"
    api = mk.conectar(int(s["nodo"]))
    try:
        if api.leer("/ppp/secret/print", f"?name={s['pppuser']}"):
            return f"MikroTik: ya existe un secret {s['pppuser']} en el router; no se tocó"
        ip = (s["ip"] or "").split(",")[0].strip()
        if ip and api.leer("/ppp/secret/print", f"?remote-address={ip}"):
            return f"MikroTik: la IP {ip} ya está en uso en el router; no se creó el secret"
        campos = {"name": s["pppuser"], "password": s["ppppass"] or "", "profile": s["profile"], "service": "pppoe",
                  "comment": f"InventaWISP: {s['nombre']}"}
        if ip:
            campos["remote-address"] = ip
        _cmd(api, ["/ppp/secret/add"] + [f"={k}={v}" for k, v in campos.items()])
        with engine.begin() as c:
            c.execute(text("REPLACE INTO iw_mk_objetos (servicio_id, router, pppuser, ip) VALUES (:s, :r, :u, :ip)"),
                      {"s": sid, "r": int(s["nodo"]), "u": s["pppuser"], "ip": ip})
        if s["estado"] == "SUSPENDIDO" and ip:
            _corte(api, ip, s["nombre"], True)
        return f"MikroTik: secret {s['pppuser']} creado con perfil {s['profile']}" + (f" e IP {ip}" if ip else "")
    finally:
        api.cerrar()


def actualizar(sid: int, antes: dict) -> str:
    """Tras editar el servicio: aplica cambio de plan/IP/clave en el secret que creó InventaWISP."""
    reg, s = _registro(sid), _servicio(sid)
    if not s:
        return ""
    if reg and int(reg["router"]) != int(s["nodo"] or 0):
        # cambió de router: quitar el secret del router anterior (si lo creó InventaWISP) y crearlo en el nuevo
        t1 = baja(sid) if habilitado(reg["router"]) else ""
        if not habilitado(reg["router"]):
            with engine.begin() as c:
                c.execute(text("DELETE FROM iw_mk_objetos WHERE servicio_id=:s"), {"s": sid})
        t2 = alta(sid)
        return "; ".join(x for x in (t1, t2) if x)
    if not habilitado(s["nodo"]):
        return ""
    if not reg:
        # aún no está en el router (alta fallida o pendiente): intentarlo ahora; si ya existe es de MikroWISP y no se toca en silencio
        t = alta(sid)
        return "" if "ya existe un secret" in t else t
    api = mk.conectar(int(reg["router"]))
    try:
        sec = api.leer("/ppp/secret/print", f"?name={reg['pppuser']}")
        if not sec:
            return f"MikroTik: no se encontró el secret {reg['pppuser']}"
        ip = (s["ip"] or "").split(",")[0].strip()
        campos = {"name": s["pppuser"], "password": s["ppppass"] or "", "profile": s["profile"] or sec[0].get("profile", "")}
        if ip:
            campos["remote-address"] = ip
        _cmd(api, ["/ppp/secret/set", f"=.id={sec[0]['.id']}"] + [f"={k}={v}" for k, v in campos.items()])
        for a in api.leer("/ppp/active/print", f"?name={reg['pppuser']}"):  # reconecta con el nuevo perfil
            _cmd(api, ["/ppp/active/remove", f"=.id={a['.id']}"])
        if reg["ip"] and reg["ip"] != ip:
            _corte(api, reg["ip"], s["nombre"], False)
            if s["estado"] == "SUSPENDIDO" and ip:
                _corte(api, ip, s["nombre"], True)
        with engine.begin() as c:
            c.execute(text("UPDATE iw_mk_objetos SET pppuser=:u, ip=:ip WHERE servicio_id=:s"), {"u": s["pppuser"], "ip": ip, "s": sid})
        return f"MikroTik: secret actualizado (perfil {campos['profile']}) y sesión reiniciada"
    finally:
        api.cerrar()


def _corte(api, ip: str, nombre: str, poner: bool):
    act = [x for x in api.leer("/ip/firewall/address-list/print", f"?list={LISTA_CORTE}", f"?address={ip}")
           if str(x.get("comment", "")).startswith("InventaWISP:")]
    if poner and not act:
        _cmd(api, ["/ip/firewall/address-list/add", f"=list={LISTA_CORTE}", f"=address={ip}", f"=comment=InventaWISP: {nombre}"])
    if not poner:
        for x in act:
            _cmd(api, ["/ip/firewall/address-list/remove", f"=.id={x['.id']}"])


def estado_cliente(cid: int, suspender: bool) -> str:
    """Suspender/activar: IP de cada servicio de InventaWISP en la lista 'morosos'."""
    _tabla()
    regs = filas("SELECT o.*, u.nombre FROM iw_mk_objetos o JOIN tblservicios s ON s.id=o.servicio_id JOIN usuarios u ON u.id=s.idcliente "
                 "WHERE s.idcliente=:c", c=cid)
    hechos = []
    for r_ in regs:
        if not habilitado(r_["router"]) or not r_["ip"]:
            continue
        api = mk.conectar(int(r_["router"]))
        try:
            _corte(api, r_["ip"], r_["nombre"], suspender)
            if suspender:
                for a in api.leer("/ppp/active/print", f"?name={r_['pppuser']}"):
                    _cmd(api, ["/ppp/active/remove", f"=.id={a['.id']}"])
            hechos.append(r_["ip"])
        finally:
            api.cerrar()
    return (f"MikroTik: {', '.join(hechos)} {'agregada(s) a' if suspender else 'quitada(s) de'} la lista {LISTA_CORTE}") if hechos else ""


def baja(sid: int) -> str:
    """Antes de borrar el servicio: quita su secret, sesión y entrada en 'morosos' (solo si lo creó InventaWISP)."""
    reg = _registro(sid)
    if not reg or not habilitado(reg["router"]):
        return ""
    api = mk.conectar(int(reg["router"]))
    try:
        for a in api.leer("/ppp/active/print", f"?name={reg['pppuser']}"):
            _cmd(api, ["/ppp/active/remove", f"=.id={a['.id']}"])
        for sct in api.leer("/ppp/secret/print", f"?name={reg['pppuser']}"):
            if str(sct.get("comment", "")).startswith("InventaWISP:"):
                _cmd(api, ["/ppp/secret/remove", f"=.id={sct['.id']}"])
        if reg["ip"]:
            _corte(api, reg["ip"], "", False)
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_mk_objetos WHERE servicio_id=:s"), {"s": sid})
        return f"MikroTik: secret {reg['pppuser']} eliminado"
    finally:
        api.cerrar()


def fallo(txt: str) -> bool:
    """True si el texto del MikroTik indica que el cambio NO quedó aplicado en el router (para avisarlo en pantalla)."""
    t = (txt or "").lower()
    return t.startswith("mikrotik:") and any(x in t for x in ("error", "no se cre", "no tiene", "ya está en uso", "no se encontr", "no se tocó"))


def seguro(fn, *a) -> str:
    """Ejecuta sin romper la pantalla: si el router falla, el error queda en el log."""
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001
        return f"MikroTik: ERROR al aplicar ({e})"
