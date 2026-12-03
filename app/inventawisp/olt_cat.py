"""Catálogos editables de SmartOLT (Profiles, VLANs, Zonas, ODB), como en MikroWISP.

MikroWISP guarda su propia lista con los nombres «tal cual están dados de alta» en SmartOLT. Aquí igual: la lista vive en
InventaWISP (iw_olt_catalogo), se llena desde InventaOLT con «Sincronizar» y se puede crear, editar y eliminar a mano.
La API (SmartOltGetProfiles/Vlans/Zonas/ODB) lee esta lista.
"""
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from .db import engine, fila, filas

r = APIRouter()
TIPOS = {"perfiles": "Profile", "vlans": "VLAN", "zonas": "Zona", "odb": "ODB"}
_LISTO = False


def tabla():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_olt_catalogo (id INT AUTO_INCREMENT PRIMARY KEY, tipo VARCHAR(10) NOT NULL, "
                       "nombre VARCHAR(120) NOT NULL DEFAULT '', sentido VARCHAR(4) NOT NULL DEFAULT '', vlan INT NULL, olt_id INT NULL, "
                       "olt VARCHAR(80) NOT NULL DEFAULT '', origen VARCHAR(12) NOT NULL DEFAULT 'manual', creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "KEY t (tipo))"))
    _LISTO = True


def _clave(tipo, x):
    if tipo == "perfiles":
        return (x["nombre"].lower(), x["sentido"])
    if tipo == "vlans":
        return (int(x["olt_id"] or 0), int(x["vlan"] or 0))
    return (x["nombre"].lower(),)


def sincronizar(tipo: str) -> int:
    """Agrega los que InventaOLT tiene y la lista no (no borra ni cambia los existentes)."""
    from . import olt
    tabla()
    fuente = {"perfiles": "/api/v1/perfiles", "vlans": "/api/v1/vlans", "zonas": "/api/v1/zonas", "odb": "/api/v1/odb"}[tipo]
    nuevos = []
    for x in olt._get(fuente) or []:
        if tipo == "perfiles":
            nuevos.append({"nombre": str(x.get("nombre") or ""), "sentido": "UP" if x.get("sentido") == "subida" else "DOWN"})
        elif tipo == "vlans":
            nuevos.append({"nombre": str(x.get("nombre") or ""), "vlan": int(x.get("vlan") or 0), "olt_id": int(x.get("olt_id") or 0),
                           "olt": str(x.get("olt") or "")})
        else:
            nuevos.append({"nombre": str(x.get("nombre") or "")})
    ya = {_clave(tipo, {"sentido": "", "vlan": 0, "olt_id": 0, **y}) for y in lista(tipo, auto=False)}
    n = 0
    with engine.begin() as c:
        for x in nuevos:
            x = {"sentido": "", "vlan": None, "olt_id": None, "olt": "", **x}
            if not x["nombre"] and tipo != "vlans":
                continue
            k = _clave(tipo, {**x, "vlan": x["vlan"] or 0, "olt_id": x["olt_id"] or 0})
            if k in ya:
                continue
            ya.add(k)
            c.execute(text("INSERT INTO iw_olt_catalogo (tipo, nombre, sentido, vlan, olt_id, olt, origen) VALUES (:t, :n, :s, :v, :oi, :o, 'inventaolt')"),
                      {"t": tipo, "n": x["nombre"][:120], "s": x["sentido"], "v": x["vlan"], "oi": x["olt_id"], "o": x["olt"][:80]})
            n += 1
    return n


def lista(tipo: str, auto: bool = True) -> list[dict]:
    tabla()
    orden = {"perfiles": "nombre, sentido", "vlans": "olt, vlan", "zonas": "nombre", "odb": "nombre"}[tipo]
    x = filas(f"SELECT * FROM iw_olt_catalogo WHERE tipo=:t ORDER BY {orden}", t=tipo)
    if not x and auto:  # primera vez: se llena desde InventaOLT
        try:
            if sincronizar(tipo):
                x = filas(f"SELECT * FROM iw_olt_catalogo WHERE tipo=:t ORDER BY {orden}", t=tipo)
        except Exception:  # noqa: BLE001
            pass
    return x


def _ir(tab, **q):
    return RedirectResponse(f"/red/smartolt?tab={tab}" + "".join(f"&{k}={quote(str(v))}" for k, v in q.items()), status_code=303)


@r.post("/red/smartolt/catalogo/{tipo}/sincronizar")
def web_sincronizar(request: Request, tipo: str):
    if tipo not in TIPOS:
        return _ir("onus")
    try:
        n = sincronizar(tipo)
    except Exception as e:  # noqa: BLE001
        return _ir(tipo, error=str(e))
    return _ir(tipo, ok=f"Sincronizado con InventaOLT: {n} nuevo(s)")


@r.post("/red/smartolt/catalogo/{tipo}/guardar")
async def web_guardar(request: Request, tipo: str):
    from . import crud
    if tipo not in TIPOS:
        return _ir("onus")
    tabla()
    fm = await request.form()
    cid = int(fm.get("id") or 0)
    d = {"nombre": (fm.get("nombre") or "").strip()[:120], "sentido": fm.get("sentido") if fm.get("sentido") in ("UP", "DOWN") else "",
         "vlan": int(fm.get("vlan") or 0) or None, "olt_id": int(fm.get("olt_id") or 0) or None, "olt": (fm.get("olt") or "").strip()[:80]}
    if tipo == "vlans" and not d["vlan"]:
        return _ir(tipo, error="Indica el número de VLAN")
    if tipo != "vlans" and not d["nombre"]:
        return _ir(tipo, error="Indica el nombre")
    if tipo == "perfiles" and not d["sentido"]:
        return _ir(tipo, error="Indica el tipo de perfil (subida o bajada)")
    if tipo == "vlans" and d["olt_id"] and not d["olt"]:
        x = next((o for o in (_olts() or []) if int(o["id"]) == d["olt_id"]), None)
        d["olt"] = x["nombre"] if x else ""
    with engine.begin() as c:
        if cid:
            c.execute(text("UPDATE iw_olt_catalogo SET nombre=:nombre, sentido=:sentido, vlan=:vlan, olt_id=:olt_id, olt=:olt WHERE id=:i AND tipo=:t"),
                      {**d, "i": cid, "t": tipo})
        else:
            c.execute(text("INSERT INTO iw_olt_catalogo (tipo, nombre, sentido, vlan, olt_id, olt) VALUES (:t, :nombre, :sentido, :vlan, :olt_id, :olt)"),
                      {**d, "t": tipo})
    crud.log(0, int(request.state.op["id"]), f"SmartOLT: {TIPOS[tipo]} {'editado' if cid else 'creado'} ({d['nombre'] or d['vlan']})")
    return _ir(tipo, ok=f"{TIPOS[tipo]} {'actualizado' if cid else 'registrado'}")


@r.post("/red/smartolt/catalogo/{tipo}/{cid:int}/eliminar")
def web_eliminar(request: Request, tipo: str, cid: int):
    from . import crud
    x = fila("SELECT nombre, vlan FROM iw_olt_catalogo WHERE id=:i AND tipo=:t", i=cid, t=tipo)
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_olt_catalogo WHERE id=:i AND tipo=:t"), {"i": cid, "t": tipo})
    if x:
        crud.log(0, int(request.state.op["id"]), f"SmartOLT: {TIPOS.get(tipo, tipo)} eliminado ({x['nombre'] or x['vlan']})")
    return _ir(tipo, ok=f"{TIPOS.get(tipo, tipo)} eliminado")


def _olts():
    from . import olt
    try:
        return olt._get("/api/v1/olts")
    except Exception:  # noqa: BLE001
        return []
