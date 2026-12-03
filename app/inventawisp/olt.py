"""Gestión de Red › SmartOLT: pantalla integrada con InventaOLT (reemplazó a SmartOLT el 03/12/2026).

Como la integración SmartOLT de MikroWISP: indicadores (autorizadas, en línea, fuera de línea, señal baja) y la lista de
ONU cruzada con los clientes de InventaWISP por la serie (tblservicios.onu_sn). Los datos salen de la API de InventaOLT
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

from .db import engine, filas, valor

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


def datos(forzar: bool = False) -> dict:
    if not forzar and _CACHE.get("t", 0) > time.time() - 60:
        return _CACHE["d"]
    olts, onus = _get("/api/v1/olts"), _get("/api/v1/onus")
    clientes = {(x["sn"] or "").strip().upper(): x for x in filas(
        "SELECT s.onu_sn sn, s.idcliente, u.nombre, u.estado FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.onu_sn<>''")}
    for o in onus:
        c = clientes.get((o.get("sn") or "").strip().upper())
        o["cliente"], o["idcliente"], o["estado_cli"] = (c["nombre"], int(c["idcliente"]), c["estado"]) if c else ("", 0, "")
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


@r.get("/red/smartolt")
def pagina_olt(request: Request, q: str = "", f: str = "", olt: int = 0, act: int = 0):
    from .main import pagina
    ctx = {"q": q, "f": f, "olt_sel": olt, "url": _aj("inventaolt_url", "https://10.240.0.21"), "hay_key": bool(_aj("inventaolt_key")),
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
                        "sin_cliente": sum(1 for o in on if not o["idcliente"])}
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
            if q:
                ql = q.lower()
                lst = [o for o in lst if ql in (o.get("sn") or "").lower() or ql in (o.get("cliente") or "").lower()
                       or ql in (o.get("nombre") or "").lower()]
            ctx.update(onus=lst, olts=d["olts"], hora=d["t"], alerta=ALERTA, critico=CRITICO)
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
