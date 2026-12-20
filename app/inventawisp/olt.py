"""Gestión de Red › SmartOLT: pantalla integrada con InventaOLT (reemplazó a SmartOLT el 03/12/2026).

Como la integración SmartOLT de MikroWISP: indicadores (autorizadas, en línea, fuera de línea, señal baja) y la lista de
ONU cruzada con los clientes de Inventa ISP por la serie (tblservicios.onu_sn). Los datos salen de la API de InventaOLT
(/api/v1/olts y /api/v1/onus, cabecera X-Token). La API key se crea en InventaOLT › Configuración › API (con la IP de
este servidor permitida) y se pega en esta pantalla; se guarda en iw_ajustes y nunca se muestra.
"""
import json
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from .db import engine, fila, filas, valor

r = APIRouter()
_CACHE: dict = {}
ALERTA, CRITICO = -25.0, -28.0   # dBm: señal baja (warning) y crítica


def _aj(k, d=""):
    return valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c=k) or d


def _get(ruta: str):
    url = _aj("inventaolt_url", "https://10.240.0.21").rstrip("/") + ruta
    key = _aj("inventaolt_key")
    if not key:
        raise PermissionError("Falta la API key de InventaOLT")
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE   # red interna, certificado propio de InventaOLT
    rq = urllib.request.Request(url, headers={"X-Token": key, "Accept": "application/json", "User-Agent": "InventaWISP"})
    try:
        with urllib.request.urlopen(rq, timeout=20, context=ctx) as resp:
            return json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        raise ConnectionError("InventaOLT rechazó la API key o la IP de este servidor (401)" if e.code == 401
                              else f"InventaOLT respondió HTTP {e.code}") from None
    except Exception as e:  # noqa: BLE001
        raise ConnectionError(f"No se pudo conectar con InventaOLT ({type(e).__name__})") from None


def _post(ruta: str, datos: dict):
    """POST a InventaOLT (form-urlencoded, como su web). Necesita una API key marcada de escritura."""
    from urllib.parse import urlencode
    url = _aj("inventaolt_url", "https://10.240.0.21").rstrip("/") + ruta
    key = _aj("inventaolt_key")
    if not key:
        raise PermissionError("Falta la API key de InventaOLT")
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    rq = urllib.request.Request(url, data=urlencode({k: v for k, v in datos.items() if v not in (None, "")}).encode(), method="POST",
                                headers={"X-Token": key, "Accept": "application/json", "User-Agent": "InventaWISP",
                                         "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(rq, timeout=120, context=ctx) as resp:
            return json.loads(resp.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as e:
        try:
            det = json.loads(e.read().decode("utf-8") or "{}")
            if isinstance(det, dict) and det.get("resultado") in ("revertida", "a_medias"):
                return det  # autorización todo o nada: la respuesta trae qué pasó con la ONU
            msg = det.get("error") or det.get("detail") or det.get("mensaje") or ""
        except Exception:  # noqa: BLE001
            msg = ""
        raise ConnectionError(f"InventaOLT respondió HTTP {e.code}" + (f": {msg}" if msg else "")) from None
    except Exception as e:  # noqa: BLE001
        raise ConnectionError(f"No se pudo conectar con InventaOLT ({type(e).__name__})") from None


def sugerencia_autorizar(sn: str) -> dict | None:
    """Si la serie está entre las ONU sin autorizar: OLT, puerto, primer ID libre del puerto y la VLAN/tipo que más
    usan las ONU de ese mismo puerto (no hay presets de autorización en InventaOLT). None si no está pendiente."""
    from collections import Counter
    sn = sn.strip().upper()
    pend = next((x for x in (_get("/api/v1/sin_configurar") or []) if (x.get("sn") or "").strip().upper() == sn), None)
    if not pend:
        return None
    onus = datos(forzar=True)["onus"]
    oid, pto = int(pend.get("olt_id") or 0), str(pend.get("puerto") or "")
    mismas = [o for o in onus if int(o.get("olt_id") or 0) == oid and str(o.get("puerto") or "") == pto]
    pon = pto.rsplit("/", 1)[0] if "/" in pto else pto
    vecinas = mismas or [o for o in onus if int(o.get("olt_id") or 0) == oid and str(o.get("puerto") or "").startswith(pon)]
    usados = {int(o.get("onu_id") or 0) for o in mismas}
    libre = next((i for i in range(1, 129) if i not in usados), None)
    vlan = Counter(str(o.get("vlan_servicio") or o.get("vlan") or "") for o in vecinas if (o.get("vlan_servicio") or o.get("vlan"))).most_common(1)
    tipo = Counter(str(o.get("tipo") or "") for o in vecinas if o.get("tipo")).most_common(1)
    cat = [t for t in (_opcional("/api/v1/tipos_onu") or []) if t.get("nombre")]
    tipos = sorted({str(t.get("nombre")) for t in cat})
    info = {str(t["nombre"]): {"eth": int(t.get("eth") or 0), "wifi": bool(t.get("wifi")), "catv": bool(t.get("catv")), "voip": int(t.get("voip") or 0),
                               "wan_web": str(t.get("wan") or "") == "web", "imagen": t.get("imagen") or ""} for t in cat}
    sids = [int(o["servicio_id"]) for o in vecinas if o.get("servicio_id")]
    router = Counter(int(x["nodo"]) for x in filas(f"SELECT nodo FROM tblservicios WHERE id IN ({','.join(map(str, sids))})") if x["nodo"]).most_common(1) if sids else []
    # tipo: el que reporta la OLT; si es «unknown», el tipo_sugerido de InventaOLT; si tampoco hay, el técnico lo confirma en la etiqueta
    # (no se adivina por las vecinas: 18/12 una HWTC G24AT se autorizó como XC220-G3)
    t_olt = str(pend.get("tipo") or "").strip()
    t_sug = str(pend.get("tipo_sugerido") or "").strip()
    sugs = [str(x) for x in (pend.get("tipos_sugeridos") or ([t_sug] if t_sug else [])) if str(x) in tipos]
    t = t_olt if t_olt and t_olt.lower() != "unknown" and t_olt in tipos else t_sug if t_sug in tipos else (sugs[0] if sugs else "")
    return {"olt_id": oid, "olt": pend.get("olt") or "", "puerto": pto, "onu_id": libre, "router_habitual": router[0][0] if router else 0, "detalle": pend.get("detalle") or "",
            "vlan": vlan[0][0] if vlan else "", "tipo": t, "tipo_vecinas": tipo[0][0] if tipo else "", "tipos": tipos, "tipos_info": info, "tipos_sugeridos": sugs,
            "tipo_confirmar": not t}


def datos_ficha(servicio_id: int) -> dict:
    """Para la ficha de la ONU en InventaOLT (Julio 07/12): dirección del servicio (o la del cliente) y nombre «DNI - Nombre»."""
    x = fila("SELECT s.direccion, u.direccion_principal, u.cedula, u.nombre FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente "
             "WHERE s.id=:i", i=int(servicio_id or 0)) or {}
    lim = lambda v: " ".join(str(v or "").split())  # noqa: E731
    nombre = " - ".join(p for p in (lim(x.get("cedula")), lim(x.get("nombre"))) if p)
    return {"direccion": lim(x.get("direccion") or x.get("direccion_principal"))[:200], "nombre": nombre[:120]}


def ubicacion(olt_id: int, puerto: str, onu_id: int, coord: str, extra: dict | None = None) -> str:
    """Pone latitud/longitud en la ficha de la ONU en InventaOLT (POST /api/v1/onu/ubicacion: solo su BD, no toca la OLT).
    Devuelve "" si salió bien, o el motivo."""
    try:
        la, lo = (float(x) for x in str(coord or "").split(",")[:2])
    except (ValueError, TypeError):
        return "sin coordenadas"
    try:
        r = _post("/api/v1/onu/ubicacion", {"olt_id": int(olt_id), "puerto": puerto, "onu_id": int(onu_id),
                                             "latitud": f"{la:.7f}", "longitud": f"{lo:.7f}", **(extra or {})})
    except Exception as e:  # noqa: BLE001
        return str(e)
    if isinstance(r, dict) and (r.get("ok") is False or r.get("resultado") == "error" or r.get("error")):
        return str(r.get("error") or r.get("aviso") or "InventaOLT no aceptó la ubicación")
    return ""


def ubicacion_servicio(servicio_id: int, coord: str) -> str:
    """Si el servicio tiene ONU vinculada, le actualiza la ubicación en InventaOLT. "" = nada que hacer o bien."""
    try:
        sns = {str(x["sn"]).upper() for x in filas("SELECT sn FROM iw_onu_vinculo WHERE servicio_id=:s", s=int(servicio_id))}
    except Exception:  # noqa: BLE001
        return ""
    if not sns:
        return ""
    try:
        onus = datos(forzar=True)["onus"]
    except Exception as e:  # noqa: BLE001
        return str(e)
    errs = []
    for o in onus:
        if (o.get("sn") or "").strip().upper().replace("-", "") in sns:
            e = ubicacion(int(o.get("olt_id") or 0), str(o.get("puerto") or ""), int(o.get("onu_id") or 0), coord, datos_ficha(servicio_id))
            if e:
                errs.append(e)
    return "; ".join(errs)


def ya_en_olt(sn: str) -> dict | None:
    """La ONU con esa serie si ya está autorizada en InventaOLT (lista recién pedida)."""
    sn = (sn or "").strip().upper()
    return next((o for o in datos(forzar=True)["onus"] if (o.get("sn") or "").strip().upper().replace("-", "") == sn), None)


def pendientes() -> list[dict]:
    """ONU vistas por las OLT y aún sin autorizar (último escaneo de InventaOLT)."""
    return [{"sn": (x.get("sn") or "").strip().upper(), "olt": x.get("olt") or "", "puerto": x.get("puerto") or "", "detalle": x.get("detalle") or ""}
            for x in (_get("/api/v1/sin_configurar") or []) if x.get("sn")]


def _opcional(ruta: str):
    """Endpoints nuevos de InventaOLT: si todavía no existen (404) devuelve None en vez de fallar."""
    try:
        return _get(ruta)
    except ConnectionError as e:
        if "HTTP 404" in str(e):
            return None
        raise


METODOS_API = [("/api/v1/olts", "Lista de OLT"), ("/api/v1/onus", "ONU, estado, señal, VLAN, PPPoE, zona, ODB"),
               ("/api/v1/vlans", "Pestaña VLANs"), ("/api/v1/zonas", "Pestaña Zonas"), ("/api/v1/perfiles", "Pestaña Profiles"),
               ("/api/v1/odb", "Pestaña ODB")]


def _probar_api() -> list[dict]:
    """Prueba en vivo cada método de InventaOLT que usa Inventa ISP."""
    out = []
    for ruta, uso in METODOS_API:
        t0 = time.time()
        try:
            x = _get(ruta)
            out.append({"ruta": ruta, "uso": uso, "ok": True, "n": len(x) if isinstance(x, list) else None,
                        "ms": int((time.time() - t0) * 1000), "det": ""})
        except (ConnectionError, PermissionError) as e:
            out.append({"ruta": ruta, "uso": uso, "ok": False, "n": None, "ms": int((time.time() - t0) * 1000),
                        "det": "no existe en InventaOLT" if "404" in str(e) else str(e)})
    return out


TABS = [("onus", "ONUs configurados"), ("vlans", "VLANs"), ("zonas", "Zonas"), ("perfiles", "Profiles"), ("odb", "ODB"), ("api", "API")]


def _tab(tab: str, onus: list) -> dict:
    """Pestañas VLANs, Zonas, Profiles y ODB: la lista editable de Inventa ISP (olt_cat) + datos de uso desde InventaOLT."""
    from collections import Counter, defaultdict
    from . import olt_cat
    cat = olt_cat.lista(tab)
    extra = {}
    try:
        if tab == "vlans":
            extra = {(int(x.get("olt_id") or 0), int(x.get("vlan") or 0)): x for x in (_opcional("/api/v1/vlans") or [])}
        elif tab == "zonas":
            extra = {str(x.get("nombre") or "").lower(): x for x in (_opcional("/api/v1/zonas") or [])}
        elif tab == "perfiles":
            extra = {(str(x.get("nombre") or "").lower(), "UP" if x.get("sentido") == "subida" else "DOWN"): x
                     for x in (_opcional("/api/v1/perfiles") or [])}
        elif tab == "odb":
            extra = {str(x.get("nombre") or "").lower(): x for x in (_opcional("/api/v1/odb") or [])}
    except (ConnectionError, PermissionError):
        pass
    for x in cat:
        k = ((int(x["olt_id"] or 0), int(x["vlan"] or 0)) if tab == "vlans" else
             ((x["nombre"].lower(), x["sentido"]) if tab == "perfiles" else x["nombre"].lower()))
        e = extra.get(k) or {}
        x["en_olt"] = bool(e)
        x["onus"] = e.get("onus")
        x["odbs"] = e.get("odbs")
        x["mbps"] = e.get("mbps")
        x["en_uplink"] = e.get("en_uplink")
        x["salidas"], x["usadas"], x["zona"] = e.get("salidas"), e.get("usadas"), e.get("zona")
    d = {"cat": cat, "olts": olt_cat._olts() if tab == "vlans" else []}
    if tab == "perfiles":
        # uso real: ONU por velocidad y planes de esos clientes en Inventa ISP
        planes = {int(x["id"]): x for x in filas("SELECT s.id, p.plan FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil")}
        uso = defaultdict(lambda: {"onus": 0, "con_cliente": 0, "planes": Counter()})
        for o in onus:
            u = uso[o.get("plan_mbps") or 0]
            u["onus"] += 1
            if o.get("servicio_id"):
                u["con_cliente"] += 1
                u["planes"][(planes.get(o["servicio_id"]) or {}).get("plan") or "sin plan"] += 1
        d["uso"] = [{"mbps": k, "onus": v["onus"], "con_cliente": v["con_cliente"], "planes": v["planes"].most_common(4)}
                    for k, v in sorted(uso.items(), key=lambda x: -x[0])]
    return d


def datos(forzar: bool = False) -> dict:
    if not forzar and _CACHE.get("t", 0) > time.time() - 60:
        return _CACHE["d"]
    olts, onus = _get("/api/v1/olts"), _get("/api/v1/onus")
    _vinculos(onus)
    for o in onus:
        o["senal"] = o.get("senal") if o.get("senal") is not None else o.get("rx")
        o["vlan"] = o.get("vlan") or o.get("vlan_servicio")
        o["odb"] = o.get("odb") or o.get("splitter") or ""
        if o["odb"] and o.get("odb_puerto"):
            o["odb"] = f'{o["odb"]} · puerto {o["odb_puerto"]}'
        try:
            o["dbm"] = float(str(o.get("senal") or "").replace("dBm", "").strip())
        except ValueError:
            o["dbm"] = None
        e = (o.get("estado") or "").lower()
        o["grupo"] = "online" if e in ("working", "online", "en_linea") else ("pwrfail" if "dying" in e or "pwr" in e else
                                                                               ("los" if e == "los" else "offline"))
    d = {"olts": olts, "onus": onus, "t": time.strftime("%H:%M:%S")}
    _CACHE.update(t=time.time(), d=d)
    return d


def _tabla():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_onu_vinculo (sn VARCHAR(40) PRIMARY KEY, servicio_id INT NOT NULL, idcliente INT NOT NULL, "
                       "metodo VARCHAR(12) NOT NULL DEFAULT 'manual', creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))
        c.execute(text("ALTER TABLE iw_onu_vinculo ADD COLUMN IF NOT EXISTS modo VARCHAR(20) NOT NULL DEFAULT 'INTERNET'"))


def _vinculos(onus: list):
    """Cruza cada ONU con un servicio de Inventa ISP. Orden: vínculo guardado (manual) › serie ONU del servicio ›
    usuario PPPoE (si la API lo trae) › nombre de la ONU = usuario PPPoE sin @… › nombre = DNI/RUC del cliente.
    Solo se acepta cuando el resultado es único."""
    import re
    _tabla()
    servs = filas("SELECT s.id, s.idcliente, s.pppuser, s.onu_sn, u.cedula, u.nombre, u.estado FROM tblservicios s "
                  "JOIN usuarios u ON u.id=s.idcliente")
    por_id = {int(x["id"]): x for x in servs}
    guardados = {x["sn"].upper(): x for x in filas("SELECT sn, servicio_id, metodo, modo FROM iw_onu_vinculo")}
    por_sn = {(x["onu_sn"] or "").strip().upper(): x for x in servs if (x["onu_sn"] or "").strip()}
    por_ppp, por_pref, por_ced = {}, {}, {}
    for x in servs:
        u = (x["pppuser"] or "").strip().lower()
        if u:
            por_ppp.setdefault(u, []).append(x)
            por_pref.setdefault(u.split("@")[0], []).append(x)
        c = re.sub(r"\D", "", x["cedula"] or "")
        if c:
            por_ced.setdefault(c, []).append(x)
    # clientes RETIRADOS: MikroWISP borra sus servicios, así que se cruzan por DNI/RUC (nombre o PPPoE de la ONU = documento)
    ret = {}
    for x in filas("SELECT id, nombre, cedula FROM usuarios WHERE estado='RETIRADO'"):
        c = re.sub(r"\D", "", x["cedula"] or "")
        if len(c) >= 8:
            ret.setdefault(c, []).append(x)

    def uno(lst):
        """Un único servicio vigente; si no hay vigentes, un único servicio de cliente RETIRADO (ONU por recuperar)."""
        lst = lst or []
        vig = [y for y in lst if y["estado"] != "RETIRADO"]
        return vig[0] if len(vig) == 1 else (lst[0] if not vig and len(lst) == 1 else None)

    for o in onus:
        sn = (o.get("sn") or "").strip().upper()
        n = (o.get("nombre") or "").strip().lower()
        pp = (o.get("pppoe") or "").strip().lower()
        ced = re.sub(r"\D", "", n)
        x, m = None, ""
        if sn in guardados and int(guardados[sn]["servicio_id"]) in por_id:
            x, m = por_id[int(guardados[sn]["servicio_id"])], "manual"
        elif sn in por_sn:
            x, m = por_sn[sn], "serie"
        elif pp and uno(por_ppp.get(pp)):
            x, m = uno(por_ppp.get(pp)), "pppoe"
        elif pp and uno(por_pref.get(pp.split("@")[0])):
            x, m = uno(por_pref.get(pp.split("@")[0])), "pppoe"
        elif n and uno(por_pref.get(n)):
            x, m = uno(por_pref.get(n)), "pppoe"
        elif ced and uno(por_ced.get(ced)):
            x, m = uno(por_ced.get(ced)), "dni"
        o["cliente"], o["idcliente"], o["servicio_id"], o["metodo"] = (x["nombre"], int(x["idcliente"]), int(x["id"]), m) if x else ("", 0, 0, "")
        o["estado_cli"] = x["estado"] if x else ""
        if not x:
            for k_ in (ced, re.sub(r"\D", "", pp.split("@")[0])):
                r_ = ret.get(k_) if k_ else None
                if r_ and len(r_) == 1:
                    o["cliente"], o["idcliente"], o["metodo"], o["estado_cli"] = r_[0]["nombre"], int(r_[0]["id"]), "dni", "RETIRADO"
                    break
        o["modo"] = (guardados.get(sn) or {}).get("modo") or "INTERNET"


def candidatos(pppoe: str = "", cedula: str = "", nombre: str = "") -> list[dict]:
    """Servicios que corresponden a una ONU recién autorizada: por usuario PPPoE exacto, por PPPoE sin @…, o por DNI/RUC."""
    import re
    pppoe, ced = (pppoe or "").strip().lower(), re.sub(r"\D", "", cedula or "")
    base = ("SELECT s.id servicio_id, s.idcliente, u.nombre, u.cedula, u.estado, s.pppuser, s.direccion, p.plan FROM tblservicios s "
            "JOIN usuarios u ON u.id=s.idcliente LEFT JOIN perfiles p ON p.id=s.idperfil WHERE u.estado<>'RETIRADO' AND ")
    if pppoe:
        x = filas(base + "LOWER(s.pppuser)=:p", p=pppoe) or filas(base + "LOWER(SUBSTRING_INDEX(s.pppuser,'@',1))=:p", p=pppoe.split("@")[0])
        if x:
            return x
    n = (nombre or "").strip().lower()
    if not ced and re.fullmatch(r"\d{8}|\d{11}", n):
        ced = n
    if ced:
        return filas(base + "u.cedula=:c", c=ced)
    if n:
        return filas(base + "LOWER(SUBSTRING_INDEX(s.pppuser,'@',1))=:p", p=n)
    return []


def registrar(sn: str, servicio_id: int, modo: str, op: int, metodo: str = "manual") -> dict:
    """Vincula la ONU (serie) con el servicio. Usado por la ventana ONU CLIENTE, el enlace desde InventaOLT y la API."""
    from . import crud
    sn = (sn or "").strip().upper()
    x = fila("SELECT id, idcliente FROM tblservicios WHERE id=:i", i=int(servicio_id or 0))
    if not sn or not x:
        raise ValueError("Falta la serie de la ONU o el servicio no existe")
    modo = "INTERNET + CATV" if (modo or "").upper().replace(" ", "") in ("INTERNET+CATV", "CATV") else "INTERNET"
    _tabla()
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_onu_vinculo (sn, servicio_id, idcliente, metodo, modo) VALUES (:s, :i, :c, :me, :m)"),
                  {"s": sn, "i": x["id"], "c": x["idcliente"], "me": metodo[:12], "m": modo})
        c.execute(text("UPDATE tblservicios SET onu_sn='' WHERE onu_sn=:s AND id<>:i"), {"s": sn, "i": x["id"]})
        c.execute(text("UPDATE tblservicios SET onu_sn=:s WHERE id=:i"), {"s": sn, "i": x["id"]})
    crud.log(int(x["idcliente"]), op, f"ONU {sn} asociada al servicio {x['id']} ({modo})" + (" vía InventaOLT" if metodo == "api" else ""))
    _CACHE.clear()
    return {"sn": sn, "servicio_id": int(x["id"]), "idcliente": int(x["idcliente"]), "modo": modo}


@r.get("/red/smartolt/registrar")
def registrar_enlace(request: Request, sn: str = "", pppoe: str = "", nombre: str = "", olt: str = "", puerto: str = "", tipo: str = "",
                     onu_id: str = "", plan_mbps: str = ""):
    """Enlace que abre InventaOLT al terminar de autorizar una ONU: abre SMARTOLT con la ventana ONU CLIENTE ya llena."""
    from urllib.parse import urlencode
    return RedirectResponse("/red/smartolt?" + urlencode({"q": sn, "reg": sn, "pppoe": pppoe, "nombre": nombre, "rolt": olt, "rpuerto": puerto,
                                                          "rtipo": tipo, "rmbps": plan_mbps}), status_code=303)


@r.post("/red/smartolt/vincular")
async def vincular(request: Request):
    """Registrar en Inventa ISP («ONU CLIENTE»): asocia la ONU (serie) a un servicio del cliente, o quita el vínculo."""
    from . import crud
    fm = await request.form()
    sn = (fm.get("sn") or "").strip().upper()
    _tabla()
    if fm.get("quitar"):
        v = filas("SELECT idcliente FROM iw_onu_vinculo WHERE sn=:s", s=sn)
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_onu_vinculo WHERE sn=:s"), {"s": sn})
            c.execute(text("UPDATE tblservicios SET onu_sn='' WHERE onu_sn=:s"), {"s": sn})
        if v:
            crud.log(int(v[0]["idcliente"]), int(request.state.op["id"]), f"ONU {sn} desvinculada")
        _CACHE.clear()
        return RedirectResponse(f"/red/smartolt?q={quote(sn)}&ok=" + quote(f"Vínculo de la ONU {sn} quitado"), status_code=303)
    try:
        registrar(sn, int(fm.get("servicio_id") or 0), fm.get("modo") or "", int(request.state.op["id"]))
    except ValueError:
        return RedirectResponse("/red/smartolt?error=" + quote("Elige el cliente y el servicio"), status_code=303)
    return RedirectResponse(f"/red/smartolt?q={quote(sn)}&ok=" + quote(f"ONU {sn} registrada en Inventa ISP"), status_code=303)


@r.get("/red/smartolt/ficha/{cid:int}.json")
def ficha_cliente(cid: int, sid: int = 0):
    """Ficha rápida del cliente (al pulsar su estado en la lista de ONU)."""
    from fastapi.responses import JSONResponse
    u = fila("SELECT u.id, u.nombre, u.cedula, u.estado, u.direccion_principal, u.telefono, u.movil, u.correo, a.fecha_suspendido, "
             "a.fecha_retirado, a.fecha_registro, a.diapago FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE u.id=:i", i=cid)
    if not u:
        return JSONResponse({"error": "Cliente no encontrado"}, status_code=404)
    s = fila("SELECT s.id, s.instalado, s.pppuser, s.direccion, p.plan, s.costo FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil "
             "WHERE s.idcliente=:c ORDER BY (s.id=:s) DESC, s.id LIMIT 1", c=cid, s=sid)
    d = fila("SELECT COUNT(*) n, COALESCE(SUM(total),0) t, MIN(vencimiento) v FROM facturas WHERE idcliente=:i AND estado='No pagado'", i=cid)
    f = lambda v: "" if not v or str(v).startswith("0000") else (v.strftime("%d/%m/%Y %H:%M") if hasattr(v, "hour") and (v.hour or v.minute) else  # noqa: E731
                                                                  (v.strftime("%d/%m/%Y") if hasattr(v, "strftime") else str(v)))
    return JSONResponse({"id": int(u["id"]), "nombre": u["nombre"], "cedula": u["cedula"] or "", "estado": u["estado"],
                         "direccion": (s or {}).get("direccion") or u["direccion_principal"] or "",
                         "telefono": " / ".join(x for x in (u["movil"], u["telefono"]) if x), "correo": u["correo"] or "",
                         "instalado": f((s or {}).get("instalado")), "registro": f(u["fecha_registro"]),
                         "suspendido": f(u["fecha_suspendido"]) if u["estado"] != "ACTIVO" else "", "retirado": f(u["fecha_retirado"]),
                         "plan": (s or {}).get("plan") or "", "pppoe": (s or {}).get("pppuser") or "", "dia_pago": u["diapago"],
                         "deuda": f"S/ {float(d['t']):,.2f}", "facturas": int(d["n"]), "vence": f(d["v"])})


@r.get("/red/smartolt/clientes.json")
def clientes_json(q: str = ""):
    from fastapi.responses import JSONResponse
    q = (q or "").strip()
    if len(q) < 2:
        return JSONResponse([])
    lst = filas("SELECT DISTINCT u.id, u.nombre, u.cedula, u.estado FROM usuarios u LEFT JOIN tblservicios s ON s.idcliente=u.id "
                "WHERE u.estado<>'RETIRADO' AND (u.nombre LIKE :l OR u.cedula LIKE :l OR s.pppuser LIKE :l OR u.id=:i) ORDER BY u.nombre LIMIT 20",
                l=f"%{q}%", i=int(q) if q.isdigit() else -1)
    return JSONResponse([{"id": int(x["id"]), "txt": f"{x['nombre']} · {x['cedula'] or ''} · {x['estado']}"} for x in lst])


@r.get("/red/smartolt/servicios.json")
def servicios_json(cliente: int = 0):
    from fastapi.responses import JSONResponse
    lst = filas("SELECT s.id, s.pppuser, s.direccion, p.plan FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil "
                "WHERE s.idcliente=:c ORDER BY s.id", c=cliente)
    return JSONResponse([{"id": int(x["id"]), "txt": f"#{x['id']} · {x['plan'] or 'sin plan'} · {x['pppuser'] or ''} · {(x['direccion'] or '')[:40]}"}
                         for x in lst])


@r.get("/red/smartolt")
def pagina_olt(request: Request, q: str = "", f: str = "", olt: int = 0, act: int = 0, tab: str = "onus"):
    from .main import pagina
    tab = tab if tab in dict(TABS) else "onus"
    ctx = {"q": q, "f": f, "olt_sel": olt, "tab": tab, "tabs": TABS, "url": _aj("inventaolt_url", "https://10.240.0.21"), "hay_key": bool(_aj("inventaolt_key")),
           "ok": request.query_params.get("ok", ""), "error": request.query_params.get("error", "")}
    if ctx["hay_key"]:
        try:
            d = datos(forzar=bool(act))
            on = d["onus"]
            ctx["k"] = {"total": len(on), "online": sum(1 for o in on if o["grupo"] == "online"),
                        "offline": sum(1 for o in on if o["grupo"] != "online"),
                        "pwrfail": sum(1 for o in on if o["grupo"] == "pwrfail"), "los": sum(1 for o in on if o["grupo"] == "los"),
                        "warning": sum(1 for o in on if o["dbm"] is not None and CRITICO < o["dbm"] <= ALERTA),
                        "critico": sum(1 for o in on if o["dbm"] is not None and o["dbm"] <= CRITICO),
                        "sin_cliente": sum(1 for o in on if not o["idcliente"]),
                        "por_metodo": {m_: sum(1 for o in on if o["metodo"] == m_) for m_ in ("manual", "serie", "pppoe", "dni")}}
            lst = on
            if olt:
                lst = [o for o in lst if int(o.get("olt_id") or 0) == olt]
            if f == "online":
                lst = [o for o in lst if o["grupo"] == "online"]
            elif f == "offline":
                lst = [o for o in lst if o["grupo"] != "online"]
            elif f == "baja":
                lst = [o for o in lst if o["dbm"] is not None and o["dbm"] <= ALERTA]
            elif f == "sin_cliente":
                lst = [o for o in lst if not o["idcliente"]]
            est = request.query_params.get("est", "")
            if est == "SIN":
                lst = [o for o in lst if not o["idcliente"]]
            elif est:
                lst = [o for o in lst if o.get("estado_cli") == est]
            ctx["est"] = est
            ctx["k"]["por_estado"] = {e_: sum(1 for o in on if o.get("estado_cli") == e_) for e_ in ("ACTIVO", "SUSPENDIDO", "RETIRADO")}
            if q:
                ql = q.lower()
                lst = [o for o in lst if ql in (o.get("sn") or "").lower() or ql in (o.get("cliente") or "").lower()
                       or ql in (o.get("nombre") or "").lower()]
            ctx.update(onus=lst, olts=d["olts"], hora=d["t"], alerta=ALERTA, critico=CRITICO)
            if request.query_params.get("reg"):
                qp = request.query_params
                sn_ = qp["reg"].strip().upper()
                ya = next((o for o in on if (o.get("sn") or "").upper() == sn_), None)
                cand = candidatos(qp.get("pppoe", ""), "", qp.get("nombre", "") or (ya or {}).get("nombre", ""))
                c0 = cand[0] if len(cand) == 1 else None
                ctx["reg"] = {"sn": sn_, "nombre": qp.get("nombre") or (ya or {}).get("nombre") or qp.get("pppoe", ""),
                              "olt": qp.get("rolt") or (ya or {}).get("olt"), "puerto": qp.get("rpuerto") or (ya or {}).get("puerto"),
                              "tipo": qp.get("rtipo") or (ya or {}).get("tipo"), "mbps": qp.get("rmbps") or (ya or {}).get("plan_mbps"),
                              "vlan": (ya or {}).get("vlan"), "zona": (ya or {}).get("zona"), "odb": (ya or {}).get("odb"), "perfil": None,
                              "idcliente": (ya or {}).get("idcliente") or (int(c0["idcliente"]) if c0 else 0),
                              "cliente": (ya or {}).get("cliente") or (c0["nombre"] if c0 else ""),
                              "servicio_id": (ya or {}).get("servicio_id") or (int(c0["servicio_id"]) if c0 else 0),
                              "modo": (ya or {}).get("modo") or "INTERNET", "buscar": qp.get("pppoe", ""), "vinculado": bool((ya or {}).get("idcliente"))}
            if tab not in ("onus", "api"):
                ctx["td"] = _tab(tab, on)
            if tab == "api":
                ctx["metodos"] = _probar_api()
        except (ConnectionError, PermissionError) as e:
            ctx["err_api"] = str(e)
    return pagina(request, "olt.html", **ctx)


@r.post("/red/smartolt/ajustes")
async def guardar(request: Request):
    fm = await request.form()
    url = (fm.get("url") or "").strip().rstrip("/")
    with engine.begin() as c:
        if url:
            c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('inventaolt_url', :v)"), {"v": url[:200]})
        if (fm.get("key") or "").strip():
            c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('inventaolt_key', :v)"), {"v": fm.get("key").strip()[:200]})
    _CACHE.clear()
    return RedirectResponse("/red/smartolt?ok=" + quote("Conexión con InventaOLT guardada"), status_code=303)


# ================================================================ PERFILES DE VELOCIDAD POR PLAN (Julio 19/12)
def _mbps(v: str) -> int:
    v = (v or "").strip().upper()
    try:
        return int(float(v.rstrip("KMG") or 0) * {"K": 0.001, "M": 1, "G": 1000}.get(v[-1:], 0.000001))
    except ValueError:
        return 0


def nombre_perfil(mbps: int) -> str:
    """Igual que InventaOLT/SmartOLT: 500 → 500M, 1000 → 1G."""
    return f"{mbps // 1000}G" if mbps >= 1000 and mbps % 1000 == 0 else f"{mbps}M"


def asegurar_perfiles_plan(velocidad: str) -> str:
    """Plan con velocidad en la OLT: crea en InventaOLT los perfiles de bajada y subida que falten (InventaOLT los crea en todas
    las OLT). Nunca toca ONUs. Devuelve un texto corto para mostrar al guardar el plan."""
    sub, _, baj = str(velocidad or "/").partition("/")
    nec = [(nombre_perfil(m), s, m) for m, s in ((_mbps(baj), "bajada"), (_mbps(sub), "subida")) if m > 0]
    if not nec:
        return "InventaOLT: el plan no tiene velocidad"
    try:
        hay = {(str(x.get("nombre")), x.get("sentido")) for x in (_get("/api/v1/perfiles") or [])}
    except Exception as e:  # noqa: BLE001
        return f"InventaOLT: no se pudo revisar los perfiles ({e})"
    faltan = [x for x in nec if (x[0], x[1]) not in hay]
    if not faltan:
        return "InventaOLT: perfiles " + " / ".join(f"{n} {s}" for n, s, _ in nec) + " ya existen"
    out = []
    for n, s, m in faltan:
        try:
            r = _post("/api/v1/perfiles_velocidad", {"nombre": n, "sentido": s, "kbps": m * 1024, "tipo": "internet", "aplicar": "si"})
            out.append(f"{n} {s} creado" + (f" ({r.get('texto')})" if isinstance(r, dict) and r.get("texto") else ""))
        except Exception as e:  # noqa: BLE001
            if "404" in str(e) or "405" in str(e):
                return ("InventaOLT aún no permite crear perfiles por la API: crea a mano en InventaOLT › Configuración › Perfiles de velocidad: "
                        + ", ".join(f"{n} ({s})" for n, s, _ in faltan))
            out.append(f"{n} {s}: {e}")
    return "InventaOLT: " + "; ".join(out)
