"""Ajustes › Aspecto de usuarios (solo administradores).

El administrador pone el aspecto (Clásico, Moderno, Inventa, Tabler), el modo (claro, oscuro o automático) y el
color principal a todos los usuarios activos o solo a los que marque. Se guarda en la misma preferencia de cada
usuario (iw_ajustes tema_<id>) que usa su menú «Aspecto», así que cada uno puede volver a cambiarlo después.
"""
import json
import re
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from .db import engine, filas, valor

r = APIRouter()

ASPECTOS = [("clasico", "Clásico"), ("moderno", "Moderno"), ("inventa", "Inventa"), ("tabler", "Tabler"), ("corporativo", "Corporativo")]
MODOS = [("claro", "Claro"), ("oscuro", "Oscuro"), ("auto", "Automático (según el equipo)")]
COLORES = [("Rojo", "#ff5b57"), ("Rosa", "#fb5597"), ("Naranja", "#f59c1a"), ("Amarillo", "#e6c200"), ("Lima", "#90ca4b"),
           ("Verde", "#32a932"), ("Turquesa", "#00acac"), ("Celeste", "#49b6d6"), ("Azul", "#2f6fd6"), ("Índigo", "#727cb6"),
           ("Morado", "#8753de"), ("Negro", "#000000")]
ROLES = {"0": "Administrador", "1": "Pagos", "2": "Soporte técnico", "3": "Vendedor"}


def _es_admin(request: Request) -> bool:
    """Solo el usuario admin (id 1) y los operadores con rol Administrador (se lee de la base, no de la sesión)."""
    op = getattr(request.state, "op", None)
    if not op:
        return False
    oid = int(op.get("id") or 0)
    return oid == 1 or str(valor("SELECT privilege FROM login WHERE id=:i AND estado=1", i=oid)) == "0"


def _sin_permiso(request: Request):
    from .main import pagina
    return pagina(request, "sin_permiso.html", mensaje="Solo un administrador puede cambiar el aspecto de otros usuarios.",
                  status_code=403)


def _usuarios() -> list[dict]:
    from .main import tema_de
    lista = filas("SELECT id, nombre, username, privilege FROM login WHERE estado=1 ORDER BY nombre")
    guardados = {int(x["clave"][5:]): x["valor"] for x in filas("SELECT clave, valor FROM iw_ajustes WHERE clave LIKE 'tema\\_%'")
                 if x["clave"][5:].isdigit()}
    for u in lista:
        t = tema_de({"id": u["id"]})
        try:
            g = json.loads(guardados.get(int(u["id"])) or "{}")  # mismo criterio que main.tema_de
            propio = bool(g.get("estilo_propio") or g.get("estilo") not in (None, "", "clasico"))
        except (ValueError, AttributeError):
            propio = False
        u.update(estilo=t["estilo"], modo=t["modo"], color=t["color"], propio=propio,
                 rol=ROLES.get(str(u["privilege"]), str(u["privilege"])), rol_k=str(u["privilege"]))
    return lista


@r.get("/ajustes/aspecto-usuarios")
def ver(request: Request):
    if not _es_admin(request):
        return _sin_permiso(request)
    from .main import pagina, temas_permitidos
    defecto = valor("SELECT valor FROM iw_ajustes WHERE clave='sistema_tema'") or "clasico"
    return pagina(request, "ajustes_aspecto.html", titulo="Aspecto de usuarios", usuarios=_usuarios(), aspectos=ASPECTOS,
                  modos=MODOS, colores=COLORES, roles=ROLES, defecto=dict(ASPECTOS).get(defecto, "Clásico"), defecto_k=defecto,
                  permitidos=temas_permitidos(),
                  ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""))


@r.post("/ajustes/aspecto-usuarios")
async def aplicar(request: Request):
    if not _es_admin(request):
        return _sin_permiso(request)
    f = await request.form()
    estilo, modo, color = f.get("estilo", ""), f.get("modo", ""), f.get("color", "")
    from .main import temas_permitidos
    estilo = estilo if estilo in temas_permitidos() or estilo == "defecto" else ""
    modo = modo if modo in dict(MODOS) else ""
    color = color if re.fullmatch(r"#[0-9a-fA-F]{6}", color or "") else ""
    if not (estilo or modo or color):
        return RedirectResponse("/ajustes/aspecto-usuarios?error=" + quote("Elige qué cambiar: aspecto, modo o color."), status_code=303)
    activos = {int(x["id"]) for x in filas("SELECT id FROM login WHERE estado=1")}
    if f.get("a_quien") == "todos":
        ids = sorted(activos)
    else:
        ids = sorted({int(x) for x in f.getlist("ids") if str(x).isdigit()} & activos)
    if not ids:
        return RedirectResponse("/ajustes/aspecto-usuarios?error=" + quote("Marca al menos un usuario."), status_code=303)
    from .main import TEMA_DEF
    with engine.begin() as c:
        for oid in ids:
            v = c.execute(text("SELECT valor FROM iw_ajustes WHERE clave=:c"), {"c": f"tema_{oid}"}).scalar()
            try:
                t = json.loads(v) if v else {}
            except ValueError:
                t = {}
            if not isinstance(t, dict):
                t = {}
            for k, d in TEMA_DEF.items():
                t.setdefault(k, d)
            if estilo == "defecto":  # vuelve a seguir el tema por defecto de Ajustes › General
                t["estilo"], t["estilo_propio"] = "clasico", 0
            elif estilo:
                t["estilo"], t["estilo_propio"] = estilo, 1
            if modo:
                t["modo"] = modo
            if color:
                t["color"] = color
            c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES (:c, :v) ON DUPLICATE KEY UPDATE valor=:v"),
                      {"c": f"tema_{oid}", "v": json.dumps(t)})
    n = len(ids)
    return RedirectResponse("/ajustes/aspecto-usuarios?ok=" + quote(f"Aplicado a {n} usuario{'s' if n != 1 else ''}. "
                                                                     "Lo verán al cargar la siguiente página."), status_code=303)


@r.post("/ajustes/aspecto-usuarios/permitidos")
async def permitidos(request: Request):
    """Qué aspectos aparecen para elegir en el menú de cada usuario y en Mi perfil, y cuál es el tema por defecto (también el del login)."""
    if not _es_admin(request):
        return _sin_permiso(request)
    f = await request.form()
    ok = [k for k, _ in ASPECTOS if k in f.getlist("permitidos")]
    defecto = f.get("defecto", "")
    if defecto not in dict(ASPECTOS):
        defecto = ok[0] if ok else "clasico"
    if defecto not in ok:
        ok.insert(0, defecto)
    with engine.begin() as c:
        for clave, v in (("temas_permitidos", json.dumps(ok)), ("sistema_tema", defecto)):
            c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES (:c, :v) ON DUPLICATE KEY UPDATE valor=:v"), {"c": clave, "v": v})
    nombres = ", ".join(dict(ASPECTOS)[k] for k in ok)
    return RedirectResponse("/ajustes/aspecto-usuarios?ok=" + quote(f"Los usuarios podrán elegir: {nombres}. Tema por defecto: {dict(ASPECTOS)[defecto]}."),
                            status_code=303)
