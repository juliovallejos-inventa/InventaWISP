"""Módulo Carros (Control Vehicular, app PHP aparte) con los usuarios y permisos de InventaWISP.

El proxy (Caddy) manda /carros/* al contenedor PHP, pero antes pregunta aquí (forward_auth a /carros/_auth) con la
cookie del operador. Si tiene sesión y algún permiso de Carros, responde 200 con su identidad y permisos en cabeceras
X-Iw-*; el puente PHP (deploy/carros/sso.php) inicia la sesión del sistema de carros con ese usuario. Sin sesión,
redirige al login de InventaWISP; sin permiso, muestra el aviso de acceso.
"""
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import acceso, permisos

r = APIRouter()


def lista_permisos() -> list[str]:
    return [k for _, its in permisos.CARROS for k, _ in its]


@r.get("/carros/_auth")
def auth(request: Request):
    op = request.state.op
    if not op:
        return RedirectResponse("/admin/login", status_code=302)
    oid = int(op["id"])
    d = acceso.datos(oid)
    if acceso.es_libre(op):
        rol, perms = "admin", lista_permisos()
    else:
        perms = [p for p in lista_permisos() if acceso.tiene(d["acceso"], "modulos/carros/" + p.replace(".", "_"))]
        rol = "admin" if perms == lista_permisos() else "iw"
    if not perms:
        return HTMLResponse("<!doctype html><meta charset=utf-8><body style='font-family:sans-serif;padding:40px'>"
                            "<h3>Sin acceso a Carros</h3><p>Tu usuario no tiene permisos del módulo Carros. Pídelos al administrador "
                            "(Ajustes › Gestión de personal › Permisos).</p><p><a href='/'>Volver a InventaWISP</a></p>", status_code=403)
    from .db import fila
    u = fila("SELECT username, nombre, correo, movil FROM login WHERE id=:i", i=oid) or {}
    h = {"X-Iw-Id": str(oid), "X-Iw-Usuario": quote(u.get("username") or op.get("username") or f"op{oid}"),
         "X-Iw-Nombre": quote(u.get("nombre") or ""), "X-Iw-Correo": quote(u.get("correo") or ""), "X-Iw-Movil": quote(u.get("movil") or ""),
         "X-Iw-Rol": rol, "X-Iw-Permisos": ",".join(perms)}
    return Response(status_code=200, headers=h)
