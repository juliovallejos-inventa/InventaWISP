"""Aprovisionamiento en el MikroTik de los clientes creados en Inventa ISP (PPPoE como MikroWISP).

Solo actúa en routers listados en iw_ajustes 'aprovisionar_routers' (ids separados por coma) y SOLO sobre objetos
que creó Inventa ISP (registro en iw_mk_objetos). Los clientes que maneja MikroWISP no se tocan.
- Alta: /ppp/secret (name=pppuser, password, profile=perfiles.profile, remote-address=ip, comment).
- Cambio de plan / IP: /ppp/secret set + corta la sesión activa para que reconecte con el nuevo perfil.
- Suspender / activar: IP en la lista 'morosos' con comentario Corte_Servicio_<id>, igual que MikroWISP, para TODOS los
  clientes; solo en routers autorizados en 'corte_routers' (si no, se simula y queda en iw_mk_simulacion).
- Baja: borra el secret y su entrada en 'morosos'.
Cada función devuelve un texto corto para el log del cliente.
"""
from sqlalchemy import text

from . import mikrotik as mk
from .db import engine, fila, filas, una_vez, valor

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


PREFIJO = "invISP_profile_"


@una_vez
def tabla_plan():
    """Julio 19/12: dónde se limita la velocidad del plan (MikroTik u OLT) y su nombre corto para el perfil invISP_profile_<corto>."""
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_plan_extra (perfil_id INT PRIMARY KEY, vel_en VARCHAR(10) NOT NULL DEFAULT 'mikrotik', "
                       "corto VARCHAR(40) NOT NULL DEFAULT '')"))
        c.execute(text("ALTER TABLE iw_plan_extra ADD COLUMN IF NOT EXISTS con_tv TINYINT NULL"))  # «Incluye TV» (Julio 22/12); NULL = aún no guardado, se mira el nombre


def _servicio(sid: int):
    tabla_plan()
    return fila("SELECT s.id, s.idcliente, s.nodo, s.pppuser, s.ppppass, s.ip, p.profile, p.plan, s.idperfil, p.velocidad, p.limitat, u.nombre, u.estado, "
                "COALESCE(x.vel_en,'mikrotik') vel_en FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente LEFT JOIN perfiles p ON p.id=s.idperfil "
                "LEFT JOIN iw_plan_extra x ON x.perfil_id=s.idperfil WHERE s.id=:i", i=sid)


def _rate(s) -> str:
    """rate-limit del perfil PPP según la velocidad del plan ('' si no hay velocidad válida)."""
    partes = [x for x in str(s.get("velocidad") or "").split("/")]
    if len(partes) != 2 or not all(_vel(x) for x in partes):
        return ""
    sub, baj = _vel(partes[0]), _vel(partes[1])
    pct = int(s.get("limitat") or 0)

    def _min(x):
        n = int(x[:-1]) * (1000 if x.endswith("G") else 1)
        return _vel(f"{max(1, n * pct // 100)}M") if pct else "0"
    return f"{sub}/{baj} 0/0 0/0 0/0 8 {_min(sub)}/{_min(baj)}" if pct else f"{sub}/{baj}"


def _perfil_inv(api, s, perfiles) -> str:
    """Perfil invISP_profile_<corto>: se crea si no existe en el router. Con velocidad en MikroTik lleva el rate-limit del plan;
    con velocidad en la OLT va sin límite. Si ya existe y no coincide, se ajusta (solo perfiles invISP_, que crea Inventa ISP)."""
    nombre = s["profile"]
    rate = _rate(s) if s.get("vel_en") != "olt" else ""
    ex = next((p for p in perfiles if p.get("name") == nombre), None)
    if ex is None:
        campos = {"name": nombre}
        if rate:
            campos["rate-limit"] = rate
        locales = [p.get("local-address") for p in perfiles if p.get("local-address")]
        if locales:
            campos["local-address"] = max(set(locales), key=locales.count)
        _cmd(api, ["/ppp/profile/add"] + [f"={k}={v}" for k, v in campos.items()])
    elif (ex.get("rate-limit") or "") != rate:
        _cmd(api, ["/ppp/profile/set", f"=.id={ex['.id']}", f"=rate-limit={rate}"])
    return nombre


def aplicar_perfil_plan(pid: int) -> str:
    """Botón del plan: crea o ajusta su perfil invISP_ en todos los routers con alta automática."""
    s = fila("SELECT p.id idperfil, p.profile, p.plan, p.velocidad, p.limitat, COALESCE(x.vel_en,'mikrotik') vel_en FROM perfiles p "
             "LEFT JOIN iw_plan_extra x ON x.perfil_id=p.id WHERE p.id=:i", i=pid)
    if not s or not str(s["profile"] or "").startswith(PREFIJO):
        return f"El plan no usa un perfil {PREFIJO}…; no se tocó ningún router"
    v = valor("SELECT valor FROM iw_ajustes WHERE clave='aprovisionar_routers'") or ""
    out = []
    for rid in [int(x) for x in v.split(",") if x.strip().isdigit()]:
        nom = valor("SELECT nodo FROM server WHERE id=:i", i=rid) or f"router {rid}"
        try:
            api = mk.conectar(rid)
            try:
                _perfil_inv(api, s, api.leer("/ppp/profile/print"))
                out.append(f"{nom}: ok")
            finally:
                api.cerrar()
        except Exception as e:  # noqa: BLE001
            out.append(f"{nom}: {e}")
    return "; ".join(out) or "No hay routers con alta automática"


def _vel(v: str) -> str:
    """500000K → 500M, 1000000K → 1G (como los perfiles que crea MikroWISP)."""
    v = (v or "").strip().upper()
    try:
        k = int(float(v[:-1]) * (1000 if v.endswith("M") else 1000000 if v.endswith("G") else 1)) if v[-1:] in "KMG" else int(int(v) / 1000)
    except (ValueError, IndexError):
        return ""
    return f"{k // 1000000}G" if k >= 1000000 and k % 1000000 == 0 else f"{k // 1000}M" if k >= 1000 and k % 1000 == 0 else f"{k}k"


def _perfil(api, s) -> str:
    """Perfil PPP del plan; si el plan no tiene uno, el «Mkws_profile_<plan>» que usa MikroWISP (se crea con la velocidad del plan)."""
    if s["profile"]:
        if str(s["profile"]).startswith(PREFIJO):
            return _perfil_inv(api, s, api.leer("/ppp/profile/print"))
        return s["profile"]
    nombre = f"Mkws_profile_{int(s['idperfil'] or 0)}"
    perfiles = api.leer("/ppp/profile/print")
    if any(p.get("name") == nombre for p in perfiles):
        return nombre
    partes = [x for x in str(s.get("velocidad") or "").split("/")]
    if len(partes) != 2 or not all(_vel(x) for x in partes) or not int(s["idperfil"] or 0):
        return ""
    sub, baj = _vel(partes[0]), _vel(partes[1])
    pct = int(s.get("limitat") or 0)
    def _min(x):
        n = int(x[:-1]) * (1000 if x.endswith("G") else 1)
        return _vel(f"{max(1, n * pct // 100)}M") if pct else "0"
    rate = f"{sub}/{baj} 0/0 0/0 0/0 8 {_min(sub)}/{_min(baj)}" if pct else f"{sub}/{baj}"
    locales = [p.get("local-address") for p in perfiles if p.get("local-address")]
    campos = {"name": nombre, "rate-limit": rate}
    if locales:
        campos["local-address"] = max(set(locales), key=locales.count)
    _cmd(api, ["/ppp/profile/add"] + [f"={k}={v}" for k, v in campos.items()])
    return nombre


def _registro(sid: int):
    _tabla()
    return fila("SELECT * FROM iw_mk_objetos WHERE servicio_id=:i", i=sid)


def cruce(nodo, usuario: str, ip: str = "") -> str:
    """Antes de crear un servicio (Julio 22/12, venta 3365): si ese usuario PPPoE ya existe en el router con OTRA IP, al conectar tomaría
    los datos anteriores. Devuelve el motivo, o "" si está libre, si es el mismo o si el router no se pudo consultar. Solo lee."""
    usuario = (usuario or "").strip()
    if not usuario or not habilitado(nodo):
        return ""
    ip = (ip or "").split(",")[0].strip()
    try:
        api = mk.conectar(int(nodo))
        try:
            hay = api.leer("/ppp/secret/print", f"?name={usuario}")
        finally:
            api.cerrar()
    except Exception:  # noqa: BLE001
        return ""
    if not hay or not ip or (hay[0].get("remote-address") or "") == ip:
        return ""
    return (f"El usuario PPPoE {usuario} ya existe en el router con la IP {hay[0].get('remote-address') or 'del perfil'}, de un servicio anterior: "
            f"al conectar no tomaría la IP {ip}. Usa otro usuario")


def alta(sid: int) -> str:
    _tabla()
    s = _servicio(sid)
    if not s:
        return ""
    if not habilitado(s["nodo"]):
        rt = valor("SELECT nodo FROM server WHERE id=:i", i=int(s["nodo"] or 0)) or f"Nº {s['nodo']}"
        return (f"MikroTik: el router {rt} no tiene alta automática; el usuario PPPoE {s['pppuser']} NO se creó en el router "
                "(créalo a mano o pide que se active ese router)")
    if not s["profile"] and not _vel(str(s.get("velocidad") or "").split("/")[0]):
        return f"MikroTik: el plan {s['plan']} no tiene perfil PPP ni velocidad; el usuario PPPoE {s['pppuser']} NO se creó en el router"
    api = mk.conectar(int(s["nodo"]))
    try:
        s = {**s, "profile": _perfil(api, s)}
        if not s["profile"]:
            return f"MikroTik: el plan {s['plan']} no tiene perfil PPP; el usuario PPPoE {s['pppuser']} NO se creó en el router"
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
            _corte(api, ip, int(sid), True)
        return f"MikroTik: secret {s['pppuser']} creado con perfil {s['profile']}" + (f" e IP {ip}" if ip else "")
    finally:
        api.cerrar()


_CAMPOS = {"pppuser": "usuario", "ppppass": "clave", "idperfil": "plan", "ip": "IP", "nodo": "router"}


def _ip1(v) -> str:
    return str(v or "").split(",")[0].strip()


def _aplicar(api, s, sec: dict, ip_ant: str, campos: dict) -> str:
    """Escribe en el secret solo lo que es distinto y, si algo cambió, reinicia su sesión para que tome el plan nuevo."""
    campos = {k: v for k, v in campos.items() if sec.get(k, None if k == "password" else "") != v}
    if not campos:
        return ""
    ip = campos.get("remote-address")
    if ip:
        otro = [x.get("name") for x in api.leer("/ppp/secret/print", f"?remote-address={ip}") if x.get(".id") != sec[".id"]]
        if otro:
            return f"MikroTik: la IP {ip} ya está en uso en el router ({otro[0]}); no se tocó el usuario {sec.get('name')}"
    _cmd(api, ["/ppp/secret/set", f"=.id={sec['.id']}"] + [f"={k}={v}" for k, v in campos.items()])
    for a in api.leer("/ppp/active/print", f"?name={sec.get('name')}"):  # reconecta con el nuevo perfil
        _cmd(api, ["/ppp/active/remove", f"=.id={a['.id']}"])
    if ip and ip_ant and ip_ant != ip:
        _corte(api, ip_ant, int(s["id"]), False)
        if s["estado"] == "SUSPENDIDO":
            _corte(api, ip, int(s["id"]), True)
    que = [t for k, t in (("name", f"usuario {campos.get('name')}"), ("profile", f"perfil {campos.get('profile')}"), ("remote-address", f"IP {ip}"),
                          ("password", "clave")) if k in campos]
    return f"MikroTik: usuario {sec.get('name')} actualizado ({', '.join(que)}) y sesión reiniciada"


def _de_mikrowisp(s, antes: dict) -> str:
    """El usuario PPPoE lo creó MikroWISP (casi todos los clientes). Julio 22/12: cambió el plan en la ficha y el router no se enteraba.
    Se lleva al router SOLO lo que se editó en la ficha; lo demás que ya estuviera distinto en el router no se toca."""
    edit = {k for k in _CAMPOS if k in antes and str(antes.get(k) or "") != str(s.get(k) or "")}
    if not edit:
        return ""
    if "nodo" in edit:
        t = alta(int(s["id"]))
        return t + f". El usuario {antes.get('pppuser')} sigue creado en el router anterior: bórralo allí"
    usuario = str(antes.get("pppuser") or s["pppuser"] or "")
    api = mk.conectar(int(s["nodo"]))
    try:
        sec = api.leer("/ppp/secret/print", f"?name={usuario}") if usuario else []
        if sec:
            campos = {}
            if "pppuser" in edit:
                campos["name"] = s["pppuser"]
            if "ppppass" in edit and s["ppppass"]:
                campos["password"] = s["ppppass"]
            if "idperfil" in edit:
                campos["profile"] = _perfil(api, s)
                if not campos["profile"]:
                    return f"MikroTik: el plan {s['plan']} no tiene perfil PPP; el usuario {usuario} no se tocó en el router"
            if "ip" in edit and _ip1(s["ip"]):
                campos["remote-address"] = _ip1(s["ip"])
            t = _aplicar(api, s, sec[0], _ip1(antes.get("ip")), campos)
            ip_r, ip_f = campos.get("remote-address") or sec[0].get("remote-address") or "", _ip1(s["ip"])
            if ip_f and ip_r and ip_r != ip_f:
                t = (t or "MikroTik: sin cambios") + f". Ojo: en el router tiene la IP {ip_r} y en la ficha {ip_f}"
            return t
    finally:
        api.cerrar()
    return alta(int(s["id"]))


def alinear(sid: int) -> str:
    """Botón «Crear o actualizar en MikroTik» de la ficha: si el usuario no está en el router lo crea; si está, le deja el plan y la IP de la ficha.
    No cambia la clave."""
    s = _servicio(sid)
    if not s or not habilitado(s["nodo"]):
        return alta(sid)
    api = mk.conectar(int(s["nodo"]))
    try:
        sec = api.leer("/ppp/secret/print", f"?name={s['pppuser']}") if s["pppuser"] else []
        if sec:
            perfil = _perfil(api, s)
            if not perfil:
                return f"MikroTik: el plan {s['plan']} no tiene perfil PPP; el usuario {s['pppuser']} no se tocó en el router"
            campos = {"profile": perfil, **({"remote-address": _ip1(s["ip"])} if _ip1(s["ip"]) else {})}
            return _aplicar(api, s, sec[0], sec[0].get("remote-address") or "", campos) or \
                f"MikroTik: el usuario {s['pppuser']} ya está igual que la ficha (perfil {perfil})"
    finally:
        api.cerrar()
    return alta(sid)


def actualizar(sid: int, antes: dict) -> str:
    """Tras editar el servicio: lleva al router el cambio de plan, IP, usuario o clave."""
    reg, s = _registro(sid), _servicio(sid)
    if not s:
        return ""
    if reg and int(reg["router"]) != int(s["nodo"] or 0):
        # cambió de router: quitar el secret del router anterior (si lo creó Inventa ISP) y crearlo en el nuevo
        t1 = baja(sid) if habilitado(reg["router"]) else ""
        if not habilitado(reg["router"]):
            with engine.begin() as c:
                c.execute(text("DELETE FROM iw_mk_objetos WHERE servicio_id=:s"), {"s": sid})
        t2 = alta(sid)
        return "; ".join(x for x in (t1, t2) if x)
    if not habilitado(s["nodo"]):
        return ""
    if not reg:
        return _de_mikrowisp(s, antes or {})
    api = mk.conectar(int(reg["router"]))
    try:
        sec = api.leer("/ppp/secret/print", f"?name={reg['pppuser']}")
        if not sec:
            return f"MikroTik: no se encontró el secret {reg['pppuser']}"
        ip = _ip1(s["ip"])
        campos = {"name": s["pppuser"], "password": s["ppppass"] or "", "profile": _perfil(api, s) or sec[0].get("profile", "")}
        if ip:
            campos["remote-address"] = ip
        t = _aplicar(api, s, sec[0], reg["ip"] or "", campos)
        if not fallo(t):
            with engine.begin() as c:
                c.execute(text("UPDATE iw_mk_objetos SET pppuser=:u, ip=:ip WHERE servicio_id=:s"), {"u": s["pppuser"], "ip": ip, "s": sid})
        return t
    finally:
        api.cerrar()


def corte_habilitado(router: int) -> bool:
    """Routers donde el administrador autorizó que Inventa ISP corte y reconecte a TODOS los clientes (también los que dejó
    MikroWISP): iw_ajustes 'corte_routers'. Mientras un router no esté ahí, el corte y la reconexión solo se simulan."""
    v = valor("SELECT valor FROM iw_ajustes WHERE clave='corte_routers'") or ""
    return str(int(router or 0)) in [x.strip() for x in v.split(",") if x.strip()]


def _marca(sid: int) -> str:
    return f"Corte_Servicio_{int(sid)}"  # el mismo comentario que usa MikroWISP: los dos sistemas reconocen las entradas


def _corte(api, ip: str, sid: int, poner: bool) -> str:
    """Lista 'morosos' como la maneja MikroWISP: address = IP del servicio, comment = Corte_Servicio_<id del servicio>.
    Las reglas del router (bloqueo y aviso a morosos, puestas por MikroWISP) hacen el resto."""
    lst = api.leer("/ip/firewall/address-list/print", f"?list={LISTA_CORTE}")
    mias = [x for x in lst if x.get("comment") == _marca(sid)
            or (x.get("address") == ip and (str(x.get("comment", "")).startswith(("Corte_Servicio_", "InventaWISP:"))))]
    if poner:
        if mias:
            return "ya estaba"
        _cmd(api, ["/ip/firewall/address-list/add", f"=list={LISTA_CORTE}", f"=address={ip}", f"=comment={_marca(sid)}"])
        return "agregada"
    for x in mias:
        _cmd(api, ["/ip/firewall/address-list/remove", f"=.id={x['.id']}"])
    return "quitada" if mias else "no estaba"


def _sim_tabla():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_mk_simulacion (id INT AUTO_INCREMENT PRIMARY KEY, fecha DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "router INT NOT NULL, servicio_id INT NOT NULL, cliente_id INT NOT NULL, accion VARCHAR(20) NOT NULL, ip VARCHAR(45) NOT NULL DEFAULT '', "
                       "detalle VARCHAR(255) NOT NULL DEFAULT '', KEY f (fecha))"))


def estado_cliente(cid: int, suspender: bool) -> str:
    """Suspender / activar en el MikroTik, para cualquier cliente (los de MikroWISP y los de Inventa ISP), como MikroWISP:
    IP de cada servicio en la lista 'morosos' con el comentario Corte_Servicio_<servicio>.
    Router autorizado en 'corte_routers' → se aplica. Si no, se simula: queda en iw_mk_simulacion lo que se habría hecho."""
    servs = filas("SELECT s.id, s.nodo, s.ip, s.pppuser FROM tblservicios s WHERE s.idcliente=:c", c=cid)
    hechos, simulados, sin_ip, errores = [], [], [], []
    for s_ in servs:
        ip, rt = (s_["ip"] or "").strip(), int(s_["nodo"] or 0)
        if not ip or ip.count(".") != 3:
            sin_ip.append(s_["pppuser"] or str(s_["id"]))
            continue
        if not corte_habilitado(rt):
            _sim_tabla()
            with engine.begin() as c:
                c.execute(text("INSERT INTO iw_mk_simulacion (router, servicio_id, cliente_id, accion, ip, detalle) VALUES (:r, :s, :c, :a, :ip, :d)"),
                          {"r": rt, "s": s_["id"], "c": cid, "a": "suspender" if suspender else "activar", "ip": ip,
                           "d": f"{'agregar a' if suspender else 'quitar de'} {LISTA_CORTE} con comentario {_marca(s_['id'])}"})
            simulados.append(ip)
            continue
        try:
            api = mk.conectar(rt)
        except Exception as e:  # noqa: BLE001
            errores.append(f"{ip}: sin conexión ({e.__class__.__name__})")
            continue
        try:
            hechos.append(f"{ip} {_corte(api, ip, int(s_['id']), suspender)}")
        except Exception as e:  # noqa: BLE001
            errores.append(f"{ip}: {e}")
        finally:
            api.cerrar()
    partes = []
    if hechos:
        partes.append(f"MikroTik: lista {LISTA_CORTE}: {', '.join(hechos)}")
    if simulados:
        partes.append(f"MikroTik (simulación, router sin corte autorizado): se {'agregaría' if suspender else 'quitaría'} {', '.join(simulados)} "
                      f"{'a' if suspender else 'de'} la lista {LISTA_CORTE}")
    if sin_ip:
        partes.append(f"MikroTik: sin IP fija, no se tocó ({', '.join(sin_ip)})")
    if errores:
        partes.append(f"MikroTik: ERROR ({'; '.join(errores)})")
    return " · ".join(partes)


def baja(sid: int) -> str:
    """Antes de borrar el servicio: quita su secret, sesión y entrada en 'morosos' (solo si lo creó Inventa ISP)."""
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
            _corte(api, reg["ip"], int(sid), False)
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


# ================================================================ REPARAR ROUTER (Julio 19/12)
def reparar_router(rid: int, aplicar: bool = False) -> tuple[str, list[str]]:
    """Deja el router como dice Inventa ISP. Sin «aplicar» solo cuenta lo que haría (no escribe).
    1) Perfiles de los planes de sus clientes: invISP_ y Mkws_ se crean o ajustan; los de otro nombre solo se avisan si faltan.
    2) Secrets PPPoE: crea los que faltan; en los que existen corrige perfil e IP si no coinciden (no cambia la clave ni borra nada).
    3) Lista 'morosos': agrega los suspendidos que falten."""
    tabla_plan()
    _tabla()
    if aplicar and not habilitado(rid):
        raise ValueError("Ese router no tiene alta automática autorizada")
    servs = filas("SELECT s.id, s.idcliente, s.nodo, s.pppuser, s.ppppass, s.ip, p.profile, p.plan, s.idperfil, p.velocidad, p.limitat, "
                  "u.nombre, u.estado, COALESCE(x.vel_en,'mikrotik') vel_en FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente "
                  "LEFT JOIN perfiles p ON p.id=s.idperfil LEFT JOIN iw_plan_extra x ON x.perfil_id=s.idperfil "
                  "WHERE s.nodo=:n AND u.estado<>'RETIRADO' AND COALESCE(s.pppuser,'')<>''", n=rid)
    det, n = [], {"perf_c": 0, "perf_a": 0, "perf_f": 0, "sec_c": 0, "sec_a": 0, "mor": 0, "err": 0}
    api = mk.conectar(rid)
    try:
        perfiles = api.leer("/ppp/profile/print")
        nombres = {p.get("name") for p in perfiles}
        # 1) perfiles
        perfil_de = {}
        for s in {int(x["idperfil"] or 0): x for x in servs}.values():
            nom = s["profile"] or f"Mkws_profile_{int(s['idperfil'] or 0)}"
            perfil_de[int(s["idperfil"] or 0)] = nom
            if nom.startswith(PREFIJO):
                rate = _rate(s) if s["vel_en"] != "olt" else ""
                ex = next((p for p in perfiles if p.get("name") == nom), None)
                if ex is None or (ex.get("rate-limit") or "") != rate:
                    k = "perf_c" if ex is None else "perf_a"
                    n[k] += 1
                    det.append(f"Perfil {nom}: {'crear' if ex is None else 'ajustar velocidad'} ({rate or 'sin velocidad'})")
                    if aplicar:
                        _perfil_inv(api, s, perfiles)
            elif nom.startswith("Mkws_profile_"):
                if nom not in nombres:
                    n["perf_c"] += 1
                    det.append(f"Perfil {nom}: crear con la velocidad del plan {s['plan']}")
                    if aplicar:
                        _perfil(api, {**s, "profile": ""})
            elif nom not in nombres:
                n["perf_f"] += 1
                det.append(f"Aviso: el perfil {nom} (plan {s['plan']}) no existe en el router; créalo a mano o ponle nombre corto al plan")
        if aplicar:
            nombres = {p.get("name") for p in api.leer("/ppp/profile/print")}
        # 2) secrets
        secretos = {x.get("name"): x for x in api.leer("/ppp/secret/print")}
        morosos = {x.get("address") for x in api.leer("/ip/firewall/address-list/print", f"?list={LISTA_CORTE}")}
        for s in servs:
            nom = perfil_de.get(int(s["idperfil"] or 0), "")
            ip = (s["ip"] or "").split(",")[0].strip()
            ex = secretos.get(s["pppuser"])
            try:
                if ex is None:
                    if not nom or (aplicar and nom not in nombres):
                        n["err"] += 1
                        det.append(f"No se crea {s['pppuser']}: su plan no tiene perfil en el router")
                        continue
                    n["sec_c"] += 1
                    det.append(f"Crear secret {s['pppuser']} ({s['nombre']}) perfil {nom}" + (f" IP {ip}" if ip else ""))
                    if aplicar:
                        campos = {"name": s["pppuser"], "password": s["ppppass"] or "", "profile": nom, "service": "pppoe",
                                  "comment": f"InventaWISP: {s['nombre']}"}
                        if ip:
                            campos["remote-address"] = ip
                        _cmd(api, ["/ppp/secret/add"] + [f"={k}={v}" for k, v in campos.items()])
                        with engine.begin() as c:
                            c.execute(text("REPLACE INTO iw_mk_objetos (servicio_id, router, pppuser, ip) VALUES (:s, :r, :u, :ip)"),
                                      {"s": s["id"], "r": rid, "u": s["pppuser"], "ip": ip})
                else:
                    cambios = {}
                    if nom and ex.get("profile") != nom and (nom in nombres or aplicar):
                        cambios["profile"] = nom
                    if ip and (ex.get("remote-address") or "") != ip:
                        cambios["remote-address"] = ip
                    if cambios:
                        n["sec_a"] += 1
                        det.append(f"Corregir secret {s['pppuser']}: " + ", ".join(f"{k} {ex.get(k) or '-'} → {v}" for k, v in cambios.items()))
                        if aplicar:
                            _cmd(api, ["/ppp/secret/set", f"=.id={ex['.id']}"] + [f"={k}={v}" for k, v in cambios.items()])
                # 3) morosos
                if s["estado"] == "SUSPENDIDO" and ip:
                    if ip not in morosos:
                        n["mor"] += 1
                        det.append(f"Agregar {ip} ({s['nombre']}) a la lista {LISTA_CORTE}")
                        if aplicar:
                            _corte(api, ip, int(s["id"]), True)
            except Exception as e:  # noqa: BLE001
                n["err"] += 1
                det.append(f"Error en {s['pppuser']}: {e}")
    finally:
        api.cerrar()
    res = (f"{len(servs)} servicios. Perfiles: {n['perf_c']} por crear, {n['perf_a']} por ajustar, {n['perf_f']} faltan (aviso). "
           f"Secrets: {n['sec_c']} por crear, {n['sec_a']} por corregir. Morosos: {n['mor']} por agregar." + (f" Errores: {n['err']}." if n["err"] else ""))
    if aplicar:
        res = res.replace("por crear", "creados").replace("por ajustar", "ajustados").replace("por corregir", "corregidos").replace("por agregar", "agregados")
    return res, det
