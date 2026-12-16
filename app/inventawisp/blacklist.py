"""Gestión de Red › Monitor BlackList: revisa si las IP públicas de la empresa aparecen en listas negras (DNSBL).

- Bloques: se registran redes de /16 a /32 (p. ej. 170.81.240.0/22) con un nombre; se revisan TODAS sus direcciones.
- Listas: consultas DNS gratuitas (Spamhaus ZEN, Barracuda, SpamCop, PSBL, Mailspike y UCEPROTECT niveles 1, 2 y 3).
  Spamhaus no responde por DNS públicos: se consulta por el DNS recursivo propio (servicio «dns», deploy/unbound).
- Revisión diaria automática (una vez por día, desde las 05:00) y botón «Revisar ahora».
- Cada aparición queda con la fecha en que se vio por primera y última vez; si deja de aparecer se marca como resuelta.
"""
import ipaddress
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

from .db import engine, fila, filas, valor

r = APIRouter()

# (zona DNS, nombre visible, página para consultar o pedir la baja)
LISTAS = [
    ("zen.spamhaus.org", "Spamhaus ZEN", "https://check.spamhaus.org/"),
    ("b.barracudacentral.org", "Barracuda", "https://www.barracudacentral.org/lookups"),
    ("bl.spamcop.net", "SpamCop", "https://www.spamcop.net/bl.shtml"),
    ("psbl.surriel.com", "PSBL", "https://psbl.org/"),
    ("bl.mailspike.net", "Mailspike", "https://mailspike.io/ip_verify"),
    ("dnsbl-1.uceprotect.net", "UCEPROTECT nivel 1 (IP)", "https://www.uceprotect.net/en/rblcheck.php"),
    ("dnsbl-2.uceprotect.net", "UCEPROTECT nivel 2 (rango)", "https://www.uceprotect.net/en/rblcheck.php"),
    ("dnsbl-3.uceprotect.net", "UCEPROTECT nivel 3 (ASN)", "https://www.uceprotect.net/en/rblcheck.php"),
]
# Qué hacer en cada lista (se muestra en la fila y en la guía de la pantalla)
COMO = {
    "zen.spamhaus.org": "Entra a check.spamhaus.org, busca la IP y usa «Request removal». Gratis e inmediato (CSS/XBL). La PBL no se pide: es normal.",
    "b.barracudacentral.org": "Formulario «Request Removal» en barracudacentral.org: IP, correo y motivo. Gratis, tarda de 12 a 24 h.",
    "bl.spamcop.net": "No tiene formulario: sale sola unas 24 h después de que deja de salir spam.",
    "psbl.surriel.com": "En psbl.org busca la IP y usa el enlace de baja. Gratis e inmediato.",
    "bl.mailspike.net": "En mailspike.io › IP Verify, pide la baja. Gratis.",
    "dnsbl-1.uceprotect.net": "Sale sola a los 7 días sin spam. No pagues la «baja exprés».",
    "dnsbl-2.uceprotect.net": "Marca el rango completo: sale solo cuando bajan las IP del rango en nivel 1. No pagues la «baja exprés».",
    "dnsbl-3.uceprotect.net": "Marca el ASN completo (tu proveedor de tránsito): no depende de ti y casi ningún servidor la usa.",
}
NOMBRE = {z: n for z, n, _ in LISTAS}
ENLACE = {z: u for z, _, u in LISTAS}
MAX_IPS = 8192          # tope de direcciones revisadas en total (dos /20)
HORA_AUTO = "05:00"
_LISTO = False
_LOCK = threading.Lock()
_ESTADO = {"corriendo": False, "hechas": 0, "total": 0}


def tablas():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_bl_bloques (id INT AUTO_INCREMENT PRIMARY KEY, red VARCHAR(43) NOT NULL, "
                       "nombre VARCHAR(100) NOT NULL DEFAULT '', activo TINYINT NOT NULL DEFAULT 1, por VARCHAR(60) NOT NULL DEFAULT '', "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY u (red))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_bl_listados (id INT AUTO_INCREMENT PRIMARY KEY, ip VARCHAR(15) NOT NULL, "
                       "lista VARCHAR(60) NOT NULL, respuesta VARCHAR(120) NOT NULL DEFAULT '', motivo VARCHAR(255) NOT NULL DEFAULT '', "
                       "primero DATETIME NOT NULL, ultimo DATETIME NOT NULL, activo TINYINT NOT NULL DEFAULT 1, resuelto DATETIME NULL, "
                       "UNIQUE KEY u (ip, lista), KEY a (activo))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_bl_corridas (id INT AUTO_INCREMENT PRIMARY KEY, fecha DATE NOT NULL, auto TINYINT NULL, "
                       "inicio DATETIME NOT NULL, fin DATETIME NULL, ips INT NOT NULL DEFAULT 0, consultas INT NOT NULL DEFAULT 0, "
                       "listadas INT NOT NULL DEFAULT 0, nuevas INT NOT NULL DEFAULT 0, avisos TEXT, por VARCHAR(60) NOT NULL DEFAULT '', "
                       "UNIQUE KEY u (fecha, auto))"))
    _LISTO = True


# ---------------------------------------------------------------- DNS
def _resolver():
    import dns.resolver
    res = dns.resolver.Resolver(configure=False)
    host = os.environ.get("BLACKLIST_DNS", "")
    ip = ""
    if host:
        try:
            ip = socket.gethostbyname(host)
        except OSError:
            ip = ""
    res.nameservers = [ip] if ip else ["1.1.1.1"]
    res.timeout, res.lifetime = 3, 6
    return res, bool(ip)


def _invertida(ip: str) -> str:
    return ".".join(reversed(ip.split(".")))


def _consulta(res, ip: str, zona: str):
    """Devuelve (estado, respuesta, motivo): estado = 'limpia' | 'listada' | 'error'."""
    import dns.exception
    import dns.resolver
    q = f"{_invertida(ip)}.{zona}"
    try:
        ans = res.resolve(q, "A")
    except dns.resolver.NXDOMAIN:
        return "limpia", "", ""
    except dns.resolver.NoAnswer:
        return "limpia", "", ""
    except (dns.exception.Timeout, dns.resolver.NoNameservers) as e:
        return "error", "", type(e).__name__
    except Exception as e:  # noqa: BLE001
        return "error", "", str(e)[:120]
    cods = sorted(a.to_text() for a in ans)
    # Spamhaus: 127.255.255.x = consulta rechazada (DNS público, límite o sin clave); no es una aparición real
    if any(c.startswith("127.255.255.") for c in cods):
        return "error", ",".join(cods), "La lista rechazó la consulta (DNS público o límite de consultas)"
    if not any(c.startswith("127.") for c in cods):
        return "error", ",".join(cods), "Respuesta inesperada"
    motivo = ""
    try:
        motivo = " ".join(b.decode(errors="ignore") for t in res.resolve(q, "TXT") for b in t.strings)[:250]
    except Exception:  # noqa: BLE001
        pass
    return "listada", ",".join(cods)[:120], motivo


def _ips(bloques) -> list[str]:
    out, vistos = [], set()
    for b in bloques:
        try:
            net = ipaddress.ip_network(b["red"], strict=False)
        except ValueError:
            continue
        for a in (net if net.num_addresses > 1 else [net.network_address]):
            s = str(a)
            if s not in vistos:
                vistos.add(s)
                out.append(s)
            if len(out) >= MAX_IPS:
                return out
    return out


def revisar(por: str = "automático", auto: bool = False) -> dict:
    """Revisa todas las IP de los bloques activos contra todas las listas."""
    tablas()
    if not _LOCK.acquire(blocking=False):
        return {"error": "Ya hay una revisión en curso"}
    try:
        try:
            with engine.begin() as c:
                cid = c.execute(text("INSERT INTO iw_bl_corridas (fecha, auto, inicio, por) VALUES (CURDATE(), :a, NOW(), :p)"),
                                {"a": 1 if auto else None, "p": por[:60]}).lastrowid
        except Exception:  # noqa: BLE001  (la automática de hoy ya corrió)
            return {"error": "La revisión automática de hoy ya se hizo"}
        bloques = filas("SELECT red FROM iw_bl_bloques WHERE activo=1")
        ips = _ips(bloques)
        res, propio = _resolver()
        tareas = [(ip, z) for ip in ips for z, _, _ in LISTAS]
        _ESTADO.update(corriendo=True, hechas=0, total=len(tareas))
        resultados = []

        def uno(t):
            out = (t[0], t[1], *_consulta(res, t[0], t[1]))
            _ESTADO["hechas"] += 1
            return out

        with ThreadPoolExecutor(max_workers=16) as ex:
            resultados = list(ex.map(uno, tareas))
        # las que no respondieron se vuelven a preguntar una vez, más despacio
        fallidas = [i for i, x in enumerate(resultados) if x[2] == "error" and not x[3].startswith("127.255.255.")]
        if fallidas:
            with ThreadPoolExecutor(max_workers=4) as ex:
                otra = list(ex.map(lambda i: (resultados[i][0], resultados[i][1], *_consulta(res, resultados[i][0], resultados[i][1])), fallidas))
            for i, x in zip(fallidas, otra):
                resultados[i] = x
        ahora = datetime.now()
        errores_por_lista: dict[str, int] = {}
        listadas, nuevas = set(), 0
        with engine.begin() as c:
            for ip, zona, est, resp, motivo in resultados:
                if est == "error":
                    errores_por_lista[zona] = errores_por_lista.get(zona, 0) + 1
                    continue
                if est == "listada":
                    listadas.add(ip)
                    prev = c.execute(text("SELECT activo FROM iw_bl_listados WHERE ip=:i AND lista=:l"), {"i": ip, "l": zona}).first()
                    if not prev or not prev[0]:
                        nuevas += 1
                    c.execute(text("INSERT INTO iw_bl_listados (ip, lista, respuesta, motivo, primero, ultimo, activo) "
                                   "VALUES (:i, :l, :r, :m, :t, :t, 1) ON DUPLICATE KEY UPDATE respuesta=:r, motivo=:m, ultimo=:t, "
                                   "primero=IF(activo=1, primero, :t), activo=1, resuelto=NULL"),
                              {"i": ip, "l": zona, "r": resp, "m": motivo, "t": ahora})
                else:
                    c.execute(text("UPDATE iw_bl_listados SET activo=0, resuelto=:t WHERE ip=:i AND lista=:l AND activo=1"),
                              {"i": ip, "l": zona, "t": ahora})
            avisos = []
            for z, n in errores_por_lista.items():
                avisos.append(f"{NOMBRE.get(z, z)}: {n} consulta(s) sin respuesta")
            if not propio:
                avisos.insert(0, "No se encontró el DNS propio (servicio «dns»): Spamhaus puede rechazar las consultas")
            c.execute(text("UPDATE iw_bl_corridas SET fin=NOW(), ips=:i, consultas=:q, listadas=:l, nuevas=:n, avisos=:a WHERE id=:c"),
                      {"i": len(ips), "q": len(tareas), "l": len(listadas), "n": nuevas, "a": "\n".join(avisos), "c": cid})
        return {"ips": len(ips), "consultas": len(tareas), "listadas": len(listadas), "nuevas": nuevas, "avisos": avisos}
    finally:
        _ESTADO["corriendo"] = False
        _LOCK.release()


def revisar_en_fondo(por: str):
    _ESTADO.update(corriendo=True, hechas=0, total=0)
    threading.Thread(target=revisar, args=(por,), daemon=True).start()


def _reloj():
    time.sleep(90)
    while True:
        try:
            tablas()
            if (datetime.now().strftime("%H:%M") >= HORA_AUTO and valor("SELECT COUNT(*) FROM iw_bl_bloques WHERE activo=1")
                    and not valor("SELECT COUNT(*) FROM iw_bl_corridas WHERE fecha=CURDATE() AND auto=1")):
                revisar("automático", auto=True)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(600)


def iniciar():
    threading.Thread(target=_reloj, daemon=True, name="blacklist").start()


# Spamhaus PBL (127.0.0.10/11): IP de clientes finales que no deben enviar correo directo. Es lo normal en un ISP y no es
# castigo: se muestra aparte como informativo y no cuenta para el aviso.
PBL = {"127.0.0.10", "127.0.0.11"}
SQL_REAL = "NOT (lista='zen.spamhaus.org' AND respuesta IN ('127.0.0.10','127.0.0.11','127.0.0.10,127.0.0.11'))"


def es_pbl(x) -> bool:
    return x["lista"] == "zen.spamhaus.org" and set((x["respuesta"] or "").split(",")) <= PBL


def activas() -> int:
    """Cantidad de IP que hoy aparecen en alguna lista de verdad (para el aviso del Inicio; sin PBL)."""
    try:
        tablas()
        return int(valor(f"SELECT COUNT(DISTINCT ip) FROM iw_bl_listados WHERE activo=1 AND {SQL_REAL}") or 0)
    except Exception:  # noqa: BLE001
        return 0


# ---------------------------------------------------------------- pantallas
def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


def _ir(ok: str = "", error: str = ""):
    return RedirectResponse("/red/blacklist?" + ("ok=" + quote(ok) if ok else "error=" + quote(error)), status_code=303)


def _clientes_por_ip(ips: list[str]) -> dict:
    if not ips:
        return {}
    out = {}
    for i in range(0, len(ips), 500):
        parte = ips[i:i + 500]
        ph = ",".join(f":i{k}" for k in range(len(parte)))
        for x in filas(f"SELECT s.ip, u.id, u.nombre, u.estado FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.ip IN ({ph})",
                       **{f"i{k}": v for k, v in enumerate(parte)}):
            out.setdefault(x["ip"], x)
    return out


@r.get("/red/blacklist")
def pantalla(request: Request, ver: str = "activas"):
    tablas()
    bloques = filas("SELECT * FROM iw_bl_bloques ORDER BY activo DESC, red")
    nets = []
    for b in bloques:
        try:
            nets.append((b, ipaddress.ip_network(b["red"], strict=False)))
        except ValueError:
            nets.append((b, None))
    cond = ("activo=1" if ver != "historial" else "1=1") + ("" if ver == "todo" else f" AND {SQL_REAL}")
    lst = filas(f"SELECT * FROM iw_bl_listados WHERE {cond} ORDER BY activo DESC, INET_ATON(ip), lista")
    cli = _clientes_por_ip(sorted({x["ip"] for x in lst}))
    grupos = {}
    for x in lst:
        x["nombre_lista"], x["enlace"], x["cliente"] = NOMBRE.get(x["lista"], x["lista"]), ENLACE.get(x["lista"], ""), cli.get(x["ip"])
        x["pbl"] = es_pbl(x)
        x["como"] = COMO.get(x["lista"], "")
        if x["pbl"]:
            x["nombre_lista"] = "Spamhaus PBL (informativo)"
        elif x["lista"] == "zen.spamhaus.org":
            cods = set((x["respuesta"] or "").split(","))
            partes = [n for c, n in (("127.0.0.2", "SBL"), ("127.0.0.3", "CSS"), ("127.0.0.9", "DROP")) if c in cods]
            partes += ["XBL"] if cods & {"127.0.0.4", "127.0.0.5", "127.0.0.6", "127.0.0.7"} else []
            x["nombre_lista"] = "Spamhaus " + "+".join(partes or ["ZEN"])
        a = ipaddress.ip_address(x["ip"])
        b = next((b for b, n in nets if n and a in n), None)
        grupos.setdefault(b["id"] if b else 0, []).append(x)
    pbl_ips = [x["ip"] for x in filas(f"SELECT DISTINCT ip FROM iw_bl_listados WHERE activo=1 AND lista='zen.spamhaus.org' AND NOT {SQL_REAL}")]
    for b, n in nets:
        b["total_ips"] = n.num_addresses if n else 0
        b["listadas"] = len({x["ip"] for x in grupos.get(b["id"], []) if x["activo"] and not x["pbl"]})
        b["pbl"] = sum(1 for ip in pbl_ips if n and ipaddress.ip_address(ip) in n)
    ult = fila("SELECT * FROM iw_bl_corridas WHERE fin IS NOT NULL ORDER BY id DESC LIMIT 1")
    return _pagina(request, "blacklist.html", bloques=bloques, grupos=grupos, ver=ver, ult=ult, listas=LISTAS, como=COMO, estado=dict(_ESTADO),
                   total_ips=sum(b["total_ips"] for b in bloques if b["activo"]), max_ips=MAX_IPS, hora_auto=HORA_AUTO)


@r.get("/red/blacklist/estado.json")
def estado_json():
    return JSONResponse(dict(_ESTADO))


@r.post("/red/blacklist/bloque")
async def bloque_guardar(request: Request):
    from . import crud
    tablas()
    f = await request.form()
    red = (f.get("red") or "").strip().replace(" ", "")
    try:
        net = ipaddress.ip_network(red, strict=False)
    except ValueError:
        return _ir(error=f"«{red}» no es una red válida. Ejemplo: 170.81.240.0/22 o una IP sola")
    if net.version != 4 or net.prefixlen < 16:
        return _ir(error="Solo redes IPv4 entre /16 y /32")
    if net.is_private:
        return _ir(error="Esa es una red privada: las listas negras solo revisan IP públicas")
    total = sum(ipaddress.ip_network(b["red"], strict=False).num_addresses for b in filas("SELECT red FROM iw_bl_bloques WHERE activo=1"))
    if total + net.num_addresses > MAX_IPS:
        return _ir(error=f"Con ese bloque se pasarían {MAX_IPS} direcciones en total")
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_bl_bloques (red, nombre, por) VALUES (:r, :n, :p) ON DUPLICATE KEY UPDATE nombre=:n, activo=1"),
                  {"r": str(net), "n": (f.get("nombre") or "")[:100], "p": request.state.op.get("usuario", "")})
    crud.log(0, int(request.state.op["id"]), f"Monitor BlackList: bloque {net} agregado")
    return _ir(ok=f"Bloque {net} agregado ({net.num_addresses} direcciones). Usa «Revisar ahora» para la primera revisión.")


@r.post("/red/blacklist/bloque/{bid:int}/quitar")
def bloque_quitar(request: Request, bid: int):
    from . import crud
    b = fila("SELECT red FROM iw_bl_bloques WHERE id=:i", i=bid)
    if not b:
        return _ir(error="Bloque no encontrado")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_bl_bloques WHERE id=:i"), {"i": bid})
    crud.log(0, int(request.state.op["id"]), f"Monitor BlackList: bloque {b['red']} quitado")
    return _ir(ok=f"Bloque {b['red']} quitado")


@r.post("/red/blacklist/revisar")
def revisar_ahora(request: Request):
    tablas()
    if _ESTADO["corriendo"]:
        return _ir(error="Ya hay una revisión en curso")
    if not valor("SELECT COUNT(*) FROM iw_bl_bloques WHERE activo=1"):
        return _ir(error="Primero agrega un bloque")
    revisar_en_fondo(request.state.op.get("usuario", "") or "manual")
    return _ir(ok="Revisión iniciada: toma unos minutos. La página se actualiza sola al terminar.")
