"""Ajustes › Actualizar sistema: subir un paquete .iwp firmado por Inventa y aplicarlo.

La app solo verifica el paquete y deja el pedido en /actualizaciones/solicitud.json; lo aplica el servidor
(deploy/aplicar-actualizacion.sh vía systemd): respaldo, instalación, reconstrucción y vuelta atrás si falla.
"""
from __future__ import annotations

import io
import json
import os
import re
import tarfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

r = APIRouter()
BASE = Path("/actualizaciones")
AQUI = Path(__file__).parent


def version() -> str:
    try:
        return (AQUI / "VERSION").read_text().strip()
    except OSError:
        return "0.0.0"


def _v(s: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", s)[:3])


def verificar(datos: bytes) -> dict:
    """Comprueba que el .iwp sea de Inventa ISP, esté firmado por Inventa y sea más nuevo. Devuelve el manifest."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    try:
        with tarfile.open(fileobj=io.BytesIO(datos), mode="r:") as t:
            man = json.load(t.extractfile("manifest.json"))
            paq = t.extractfile("paquete.tar.gz").read()
            firma = t.extractfile("paquete.firma").read()
    except (tarfile.TarError, KeyError, AttributeError, ValueError):
        raise ValueError("El archivo no es un paquete de Inventa ISP (.iwp).")
    if man.get("producto") != "InventaWISP":
        raise ValueError("El paquete no es de Inventa ISP.")
    try:
        load_pem_public_key((AQUI / "firma_publica.pem").read_bytes()).verify(firma, paq)
    except InvalidSignature:
        raise ValueError("Firma inválida: el paquete no fue firmado por Inventa. No se puede aplicar.")
    import hashlib
    if man.get("sha256") and hashlib.sha256(paq).hexdigest() != man["sha256"]:
        raise ValueError("El paquete está dañado (no coincide su huella).")
    if _v(man.get("version", "0")) <= _v(version()):
        raise ValueError(f"La versión {man.get('version')} no es más nueva que la instalada ({version()}).")
    return man


def estado() -> dict:
    try:
        e = json.loads((BASE / "estado.json").read_text())
    except (OSError, ValueError):
        e = {"estado": "", "mensaje": "", "fecha": ""}
    e["pendiente"] = (BASE / "solicitud.json").exists()
    e["version"] = version()
    e["servicio"] = BASE.is_dir()
    return e


def historial() -> list[dict]:
    try:
        filas = (BASE / "historial.log").read_text().strip().splitlines()
    except OSError:
        return []
    out = []
    for f in reversed(filas[-30:]):
        p = (f.split("|") + [""] * 6)[:6]
        out.append({"fecha": p[0], "desde": p[1], "hasta": p[2], "resultado": p[3], "por": p[4], "detalle": p[5]})
    return out


@r.get("/ajustes/actualizar", response_class=HTMLResponse)
def pagina(request: Request):
    from .main import pagina as _p
    return _p(request, "actualizar.html", est=estado(), hist=historial(), ok=request.query_params.get("ok", ""),
              error=request.query_params.get("error", ""))


@r.get("/ajustes/actualizar/estado.json")
def estado_json():
    return JSONResponse(estado())


@r.post("/ajustes/actualizar")
async def subir(request: Request):
    from urllib.parse import quote
    form = await request.form()
    a = form.get("paquete")
    if not getattr(a, "filename", ""):
        return RedirectResponse("/ajustes/actualizar?error=" + quote("Selecciona el archivo .iwp"), status_code=303)
    if not BASE.is_dir():
        return RedirectResponse("/ajustes/actualizar?error=" + quote("Este servidor no tiene activado el actualizador (deploy/instalar-servicios.sh)."), status_code=303)
    if (BASE / "solicitud.json").exists() or estado().get("estado") == "en_proceso":
        return RedirectResponse("/ajustes/actualizar?error=" + quote("Ya hay una actualización en curso."), status_code=303)
    datos = await a.read()
    try:
        man = verificar(datos)
    except ValueError as e:
        return RedirectResponse("/ajustes/actualizar?error=" + quote(str(e)), status_code=303)
    (BASE / "paquetes").mkdir(parents=True, exist_ok=True)
    nombre = f"inventawisp-{man['version']}.iwp"
    (BASE / "paquetes" / nombre).write_bytes(datos)
    op = request.state.op
    (BASE / "estado.json").write_text(json.dumps({"estado": "en_proceso", "mensaje": f"En cola: versión {man['version']}",
                                                  "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}))
    (BASE / "solicitud.json").write_text(json.dumps({"archivo": nombre, "por": op.get("usuario", ""), "notas": man.get("notas", "")}))
    from . import crud
    crud.log(0, int(op["id"]), f"Actualización solicitada: {version()} → {man['version']}")
    return RedirectResponse("/ajustes/actualizar?ok=" + quote(f"Paquete {man['version']} verificado. Se está aplicando…"), status_code=303)
