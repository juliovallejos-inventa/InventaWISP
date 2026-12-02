"""Tareas (agenda de trabajo), igual que MikroWISP: lista por fecha y estado, Todas/Mis tareas,
y formulario con subtareas (guardadas en el formato serializado de MikroWISP)."""
from datetime import date, datetime
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud, phpser
from .crud import Campo
from .db import engine, fila, filas

r = APIRouter()
ESTADOS = [("0", "PENDIENTE"), ("1", "CERRADO"), ("2", "EN CURSO")]
COLORES = {"0": "#e69a28", "1": "#43a047", "2": "#2f6fd6"}


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


@r.get("/tareas")
def lista(request: Request, fecha: str = "", estado: str = "", mias: int = 0, vista: str = ""):
    from datetime import date as _d
    if "fecha" not in request.query_params:
        fecha = _d.today().isoformat()  # como MikroWISP: por defecto las tareas de hoy (la X quita el filtro)
    cond, p = ["1=1"], {}
    if fecha:
        cond.append("DATE(t.fecha_inicio)=:f"); p["f"] = fecha
    if estado != "":
        cond.append("t.estado=:e"); p["e"] = estado
    if mias:
        cond.append("t.operador=:o"); p["o"] = request.state.op["id"]
    filas_ = filas(f"SELECT t.id, t.titulo, t.estado, t.fecha_inicio, t.horas, t.minutos, l.nombre operador, d.dp departamento, "
                   f"u.nombre cliente FROM tareas t LEFT JOIN login l ON l.id=t.operador LEFT JOIN departamentos d ON d.id=t.departamento "
                   f"LEFT JOIN usuarios u ON u.id=t.cliente WHERE {' AND '.join(cond)} ORDER BY t.fecha_inicio DESC LIMIT 300", **p)
    for x in filas_:
        e = str(x["estado"])
        x["estado"], x["estado_color"] = dict(ESTADOS).get(e, e), COLORES.get(e)
        x["duracion"] = f"{int(x['horas'] or 0)}h {int(x['minutos'] or 0)}m"
    q = lambda **k: "/tareas?" + "&".join(f"{a}={b}" for a, b in {"fecha": fecha, "mias": mias, "vista": vista, "estado": estado, **k}.items() if b not in ("", 0, None))  # noqa: E731
    antes = (f'<div class="ta-top"><a class="btn" href="/tareas/nueva"><i class="fa-solid fa-plus"></i> Agregar Tarea</a>'
             f'<span class="ta-der"><span class="grupo"><a class="btn {"prim" if not mias else ""}" href="{q(mias=0)}">Todas las tareas</a>'
             f'<a class="btn {"prim" if mias else ""}" href="{q(mias=1)}">Mis Tareas</a></span>'
             f'<span class="grupo"><a class="btn {"prim" if vista == "crono" else ""}" href="{q(vista="crono")}">Cronología</a>'
             f'<a class="btn {"prim" if vista != "crono" else ""}" href="{q(vista="")}">Tareas</a></span></span></div>'
             '<style>.ta-top{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:10px}.ta-der{display:flex;gap:12px;flex-wrap:wrap}</style>')
    barra = (f'<form style="display:flex;gap:6px;align-items:center;margin:0 0 0 auto" onchange="this.submit()"><input type="hidden" name="mias" value="{mias}">'
             f'<input type="hidden" name="vista" value="{vista}"><a href="/tareas?fecha=&mias={mias}" title="Quitar fecha" style="color:#333;font-size:16px">'
             f'<i class="fa-solid fa-xmark"></i></a><input class="f" type="date" name="fecha" value="{fecha}">'
             '<select class="f" name="estado"><option value="">Estado</option>' +
             "".join(f'<option value="{v}" {"selected" if v == estado else ""}>{t}</option>' for v, t in ESTADOS) + "</select></form>")
    if vista == "crono":
        import html as _h
        dias = {}
        for x in filas_:
            dias.setdefault(str(x["fecha_inicio"])[:10], []).append(x)
        crono = "".join(f'<h3 class="subt">{d}</h3>' + "".join(
            f'<div class="crono-i"><span class="crono-h">{str(x["fecha_inicio"])[11:16]}</span><span class="lbl" style="background:{x["estado_color"]}">'
            f'{x["estado"]}</span> <a href="/tareas/{int(x["id"])}" data-modal="md">{_h.escape(x["titulo"] or "")}</a> '
            f'<small>{_h.escape(x["operador"] or "")} · {x["duracion"]}{" · " + _h.escape(x["cliente"]) if x["cliente"] else ""}</small></div>'
            for x in sorted(v, key=lambda y: str(y["fecha_inicio"]))) for d, v in sorted(dias.items(), reverse=True)) or "<p>No hay tareas.</p>"
        crono += '<style>.crono-i{padding:8px 10px;border-left:3px solid #2f6fd6;margin:0 0 6px 6px;background:#f7f9fb}.crono-h{font-weight:700;margin-right:8px}</style>'
        return _pagina(request, "lista.html", titulo="Tareas · Cronología", pk="id", filas=[], columnas=[], antes=antes, pie=crono,
                       arriba=barra.replace("margin:0 0 0 auto", "margin:0 0 12px auto"))
    return _pagina(request, "lista.html", titulo="Tareas", pk="id", filas=filas_, antes=antes, barra=barra,
                   columnas=[("titulo", "Título", "link"), ("estado", "Estado", "lbl"), ("fecha_inicio", "Fecha", ""),
                             ("duracion", "Duración", ""), ("operador", "Operador", ""), ("departamento", "Departamento", ""),
                             ("cliente", "Cliente", "")],
                   url_editar="/tareas/{id}", url_eliminar="/tareas/{id}/eliminar")


def _grupos():
    ops = [("0", "Ninguno")] + [(str(x["id"]), x["nombre"]) for x in filas("SELECT id, nombre FROM login WHERE estado=1 ORDER BY nombre")]
    dps = [("0", "Ninguno")] + [(str(x["id"]), x["dp"]) for x in filas("SELECT id, dp FROM departamentos ORDER BY id")]
    return [("Nueva Tarea", [
        Campo("titulo", "Título", requerido=True), Campo("estado", "Estado", "select", ESTADOS),
        Campo("fecha_inicio", "Fecha", ayuda="AAAA-MM-DD HH:MM", requerido=True), Campo("departamento", "Departamento", "select", dps),
        Campo("horas", "Duración (horas)", "select", [(str(i), str(i)) for i in range(0, 24)]),
        Campo("minutos", "Duración (minutos)", "select", [(str(i), str(i)) for i in range(0, 60, 5)]),
        Campo("operador", "Operador", "select", ops), Campo("cliente", "Cliente (ID)", "numero", ayuda="ID del cliente (0 = ninguno)"),
        Campo("direccion", "Dirección"), Campo("gps", "GPS", ayuda="Latitud,Longitud"), Campo("descripcion", "Descripción", "area"),
        Campo("subtareas", "Subtareas", "area", ayuda="Una por línea. Marca con [x] al inicio las terminadas.")])]


@r.get("/tareas/nueva")
@r.get("/tareas/{tid:int}")
def form(request: Request, tid: int = 0):
    v = dict(fila("SELECT * FROM tareas WHERE id=:i", i=tid) or {}) if tid else {
        "estado": "0", "fecha_inicio": datetime.now().strftime("%Y-%m-%d %H:%M"), "horas": "1", "minutos": "0", "cliente": "0"}
    if tid and v:
        subs = phpser.loads(v.get("tareas") or "") or {}
        v["subtareas"] = "\n".join(("[x] " if str(s.get("estado")) == "1" else "") + str(s.get("tarea", "")) for s in subs.values())
        v["cliente"] = int(v.get("cliente") or 0)
    return _pagina(request, "form.html", titulo="Editar Tarea" if tid else "Nueva Tarea", grupos=_grupos(), valores=v, volver="/tareas")


@r.post("/tareas/nueva")
@r.post("/tareas/{tid:int}")
async def guardar(request: Request, tid: int = 0):
    try:
        d = crud.valores_form([c for _, cs in _grupos() for c in cs], await request.form())
        subs = {}
        for i, linea in enumerate([x.strip() for x in (d.pop("subtareas", "") or "").splitlines() if x.strip()]):
            hecho = linea.lower().startswith("[x]")
            subs[i] = {"estado": "1" if hecho else "0", "tarea": linea[3:].strip() if hecho else linea}
        d["tareas"] = phpser.dumps(subs)
        if d["estado"] == "1" and not tid:
            d["fecha_fin"] = datetime.now()
        if not tid:
            d = crud.completar("tareas", {**d, "idproyecto": 1})
        crud.guardar("tareas", "id", tid, d)
    except Exception as e:  # noqa: BLE001
        return RedirectResponse(f"/tareas/{tid or 'nueva'}?error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/tareas?ok=" + quote("Tarea guardada"), status_code=303)


@r.post("/tareas/{tid:int}/eliminar")
def eliminar(tid: int):
    crud.eliminar("tareas", "id", tid)
    return RedirectResponse("/tareas?ok=" + quote("Tarea eliminada"), status_code=303)
