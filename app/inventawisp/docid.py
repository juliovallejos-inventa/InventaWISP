"""Validar DNI (RENIEC) o RUC (SUNAT) por internet, como el botón de MikroWISP.

MikroWISP usa un servicio propio; Inventa ISP usa un proveedor que Inventa elige en
Ajustes > General (token propio, registro gratuito con límite mensual):
  - decolecta  : https://api.decolecta.com  (antes apis.net.pe)
  - apisperu   : https://dniruc.apisperu.com
Devuelve {"estado": "ok"|"error", "salida": mensaje, "data": {"nombre", "direccion"}}.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

from .db import filas

PROVEEDORES = [("decolecta", "Decolecta (antes apis.net.pe)"), ("apisperu", "APIsPERU (apisperu.com)")]


def _cfg():
    return {r["clave"]: r["valor"] for r in filas("SELECT clave, valor FROM iw_ajustes WHERE clave LIKE 'docid_%'")}


def _get(url, headers=None):
    rq = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "InventaWISP", **(headers or {})})
    with urllib.request.urlopen(rq, timeout=12) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def _unir(*partes):
    return " ".join(p.strip() for p in partes if p and str(p).strip())


def consultar(codigo: str) -> dict:
    codigo = "".join(ch for ch in (codigo or "") if ch.isdigit())
    if len(codigo) not in (8, 11):
        return {"estado": "error", "salida": "Ingresa un DNI (8 dígitos) o RUC (11 dígitos)"}
    cfg = _cfg()
    prov, token = cfg.get("docid_proveedor") or "decolecta", (cfg.get("docid_token") or "").strip()
    if not token:
        return {"estado": "error", "salida": "Falta el token del proveedor de validación (Ajustes > General > Validación DNI/RUC)"}
    es_dni = len(codigo) == 8
    q = urllib.parse.quote(codigo)
    try:
        if prov == "apisperu":
            d = _get(f"https://dniruc.apisperu.com/api/v1/{'dni' if es_dni else 'ruc'}/{q}?token={urllib.parse.quote(token)}")
            if es_dni:
                nombre = _unir(d.get("nombres"), d.get("apellidoPaterno"), d.get("apellidoMaterno"))
                direccion = ""
            else:
                nombre, direccion = d.get("razonSocial", ""), d.get("direccion", "")
        else:
            h = {"Authorization": "Bearer " + token}
            if es_dni:
                d = _get(f"https://api.decolecta.com/v1/reniec/dni?numero={q}", h)
                nombre = (d.get("full_name") or _unir(d.get("first_name"), d.get("first_last_name"), d.get("second_last_name"))
                          or _unir(d.get("nombres"), d.get("apellidoPaterno"), d.get("apellidoMaterno")) or d.get("nombre", ""))
                direccion = ""
            else:
                d = _get(f"https://api.decolecta.com/v1/sunat/ruc?numero={q}", h)
                nombre = d.get("razon_social") or d.get("razonSocial") or d.get("nombre", "")
                direccion = d.get("direccion", "")
    except urllib.error.HTTPError as e:
        msg = {401: "Token no válido", 403: "Token sin permiso o sin saldo", 404: "Documento no encontrado",
               422: "Documento no válido", 429: "Límite de consultas alcanzado"}.get(e.code, f"Error del proveedor ({e.code})")
        return {"estado": "error", "salida": msg}
    except Exception:  # noqa: BLE001
        return {"estado": "error", "salida": "No se pudo consultar el proveedor (sin conexión o tiempo agotado)"}
    if not nombre:
        return {"estado": "error", "salida": "Documento no encontrado"}
    if direccion in ("-", "--"):
        direccion = ""
    return {"estado": "ok", "salida": "Nº Identificación correcto", "data": {"nombre": nombre.strip(), "direccion": (direccion or "").strip()}}
