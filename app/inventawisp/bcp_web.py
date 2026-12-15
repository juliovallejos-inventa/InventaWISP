"""Módulos › Pagos BCP: «Validar cobros» (archivos de recaudación del BCP → pagos directo en la base) y «Generar archivo CREP».

Mismo flujo que el Procesador de Pagos que usa Inventa, pero sin pasar por la API de MikroWISP:
subir TXT → lote validado → vista previa → cola de envío (pagar) → errores editables y reenvío → historial y calendario.
"""
from __future__ import annotations

import calendar
import csv
import io
import json
import zipfile
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import text

from . import bcp
from .db import engine, fila, filas

r = APIRouter()
PEST = [("calendario", "/bcp/calendario", "Calendario de recaudación"), ("cobros", "/bcp/cobros", "Validar cobros"),
        ("crep", "/bcp/crep-generar", "Generar archivo CREP")]


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, pestanas_bcp=PEST, **ctx)


def _ir(url, ok="", error=""):
    q = ("ok=" + quote(ok)) if ok else ("error=" + quote(error)) if error else ""
    return RedirectResponse(url + (("&" if "?" in url else "?") + q if q else ""), status_code=303)


def _op(request) -> int:
    return int(request.state.op["id"])


def _lotes_de(s: str) -> list[int]:
    return [int(x) for x in (s or "").split(",") if x.strip().isdigit()]


# ---------------------------------------------------------------- Validar cobros: lotes
@r.get("/bcp")
def bcp_inicio(request: Request):
    """Pagos BCP: abre la primera pestaña que el operador puede usar."""
    from . import acceso
    op = request.state.op
    for _, url, _ in PEST:
        if acceso.puede(op, "GET", url):
            return RedirectResponse(url, status_code=303)
    return RedirectResponse("/bcp/cobros", status_code=303)


@r.get("/bcp/cobros", response_class=HTMLResponse)
def cobros(request: Request):
    lotes = filas("SELECT l.id, l.archivo, l.sha256, l.formato, l.registros, l.total, l.estado, l.errores, l.subido, l.banco, "
                  "COALESCE(NULLIF(g.nombre,''), g.username) por, "
                  "(SELECT COUNT(*) FROM iw_bcp_item i WHERE i.lote_id=l.id AND i.estado='exito') exitos, "
                  "(SELECT COUNT(*) FROM iw_bcp_item i WHERE i.lote_id=l.id AND i.estado='pendiente') pendientes "
                  "FROM iw_bcp_lote l LEFT JOIN login g ON g.id=l.subido_por ORDER BY l.id DESC")
    # los lotes recién importados vienen marcados (listos para «Procesar seleccionados»); los anteriores, desmarcados
    nuevos = {int(x) for x in (request.query_params.get("nuevos") or "").split(",") if x.strip().isdigit()}
    return _pagina(request, "bcp_cobros.html", pest="cobros", lotes=lotes, nuevos=nuevos)


@r.post("/bcp/subir")
async def subir(request: Request):
    form = await request.form()
    archivos = [a for a in form.getlist("archivos") if getattr(a, "filename", "")]
    if not archivos:
        return _ir("/bcp/cobros", error="Selecciona al menos un archivo TXT")
    ok, errores, ids = 0, [], []
    for a in archivos:
        datos = await a.read()
        try:
            if len(datos) > 8_000_000:
                raise bcp.ErrorBCP("El archivo es demasiado grande.")
            ids.append(bcp.guardar_lote(a.filename or "pagos.txt", datos, _op(request)))
            ok += 1
        except (bcp.ErrorBCP, UnicodeDecodeError) as e:
            errores.append(f"{a.filename}: {e}")
    msg = ""
    if ids:
        n = filas("SELECT estado, COUNT(*) n FROM iw_bcp_item WHERE lote_id IN (" + ",".join(map(str, ids)) + ") GROUP BY estado")
        c = {x["estado"]: x["n"] for x in n}
        msg = (f"{ok} archivo(s) importado(s): {sum(c.values())} registros, {c.get('pendiente', 0)} pendientes y "
               f"{c.get('ya_procesado', 0)} ya procesados.")
    destino = "/bcp/cobros" + (f"?nuevos={','.join(map(str, ids))}" if ids else "")
    if errores:
        return _ir(destino, error=(msg + " " if msg else "") + "No se importó: " + " · ".join(errores))
    return _ir(destino, ok=msg + (" Los archivos nuevos ya quedaron marcados para procesar." if ids else ""))


@r.get("/bcp/lote/{lid:int}/txt")
def lote_txt(lid: int):
    x = fila("SELECT archivo, contenido FROM iw_bcp_lote WHERE id=:i", i=lid)
    if not x or not x["contenido"]:
        return _ir("/bcp/cobros", error="Este lote no tiene el TXT original guardado")
    return Response(bytes(x["contenido"]), media_type="text/plain",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(x['archivo'])}"})


@r.get("/bcp/lote/{lid:int}/zip")
def lote_zip(lid: int):
    """Expediente del lote: TXT original + resultado de cada registro (CSV) + resumen."""
    x = fila("SELECT * FROM iw_bcp_lote WHERE id=:i", i=lid)
    if not x:
        return _ir("/bcp/cobros", error="Lote no encontrado")
    items = bcp.items_de([lid])
    res = bcp.resumen(items)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if x["contenido"]:
            z.writestr(x["archivo"], bytes(x["contenido"]))
        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(["Cod. cliente", "Factura", "Fecha/hora", "Operación", "Monto", "Exceso", "Canal", "Estado", "Mensaje", "Editado", "Original"])
        for it in items:
            o = fila("SELECT original FROM iw_bcp_item WHERE id=:i", i=it["id"])["original"] or ""
            w.writerow([it["cliente"], it["factura"], it["fecha"], it["operacion"], f"{it['monto']:.2f}", f"{it['exceso']:.2f}",
                        it["origen"], bcp.ESTADOS.get(it["estado"], it["estado"]), it["mensaje"], "Sí" if it["editado"] else "", o])
        z.writestr("resultados.csv", "﻿" + s.getvalue())
        z.writestr("resumen.txt", "\n".join([
            f"Lote {lid} · {x['archivo']}", f"Formato: {x['formato']} · SHA-256: {x['sha256']}", f"Importado: {x['subido']}",
            f"Registros: {res['total']} · Éxitos: {res['exito']} · Ya procesados: {res['ya']} · Errores: {res['error']} · Pendientes: {res['pendiente']}",
            f"Total recibido: S/ {res['recibido']:.2f} · Enviado y confirmado: S/ {res['enviado']:.2f} · Exceso: S/ {res['exceso']:.2f} · Faltante: S/ {res['faltante']:.2f}",
            "", "Observaciones del archivo:", x["errores"] or "Ninguna"]))
    nombre = f"Expediente-lote-{lid}.zip"
    return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@r.post("/bcp/lote/{lid:int}/eliminar")
def lote_eliminar(request: Request, lid: int):
    n = fila("SELECT COUNT(*) n FROM iw_bcp_item WHERE lote_id=:l AND estado='exito'", l=lid)["n"]
    if n:
        return _ir("/bcp/cobros", error=f"El lote tiene {n} pagos registrados: no se puede eliminar (quedaría sin historial).")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_bcp_item WHERE lote_id=:l"), {"l": lid})
        c.execute(text("DELETE FROM iw_bcp_lote WHERE id=:l"), {"l": lid})
    from . import crud
    crud.log(0, _op(request), f"Pagos BCP: lote {lid} eliminado")
    return _ir("/bcp/cobros", ok="Lote eliminado")


# ---------------------------------------------------------------- Validar cobros: proceso de uno o varios lotes
@r.get("/bcp/proceso", response_class=HTMLResponse)
def proceso(request: Request, l: str = ""):
    ids = _lotes_de(l)
    lotes = filas("SELECT l.*, COALESCE(NULLIF(g.nombre,''), g.username) por FROM iw_bcp_lote l LEFT JOIN login g ON g.id=l.subido_por "
                  "WHERE l.id IN (" + (",".join(map(str, ids)) or "0") + ") ORDER BY l.id")
    if not lotes:
        return _ir("/bcp/cobros", error="Selecciona al menos un lote")
    items = bcp.items_de([x["id"] for x in lotes])
    return _pagina(request, "bcp_proceso.html", pest="cobros", lotes=lotes, items=items, res=bcp.resumen(items),
                   ids=",".join(str(x["id"]) for x in lotes), estados=bcp.ESTADOS)


@r.post("/bcp/proceso/validar")
def proceso_validar(request: Request, l: str = ""):
    ids = _lotes_de(l)
    r_ = bcp.validar_lotes(ids)
    items = bcp.items_de(ids)
    return JSONResponse({"ok": True, "salida": f"Revalidado: {r_['ya_procesados']} ya estaban pagadas en el sistema",
                         "items": items, "res": bcp.resumen(items)})


@r.get("/bcp/proceso/resumen")
def proceso_resumen(l: str = ""):
    return JSONResponse(bcp.resumen(bcp.items_de(_lotes_de(l))))


@r.post("/bcp/item/{iid:int}/enviar")
def item_enviar(request: Request, iid: int):
    try:
        return JSONResponse({"ok": True, "item": bcp.procesar_item(iid, _op(request))})
    except bcp.ErrorBCP as e:
        return JSONResponse({"ok": False, "salida": str(e)}, status_code=400)


@r.post("/bcp/item/{iid:int}/editar")
async def item_editar(request: Request, iid: int):
    d = dict(await request.form())
    try:
        return JSONResponse({"ok": True, "item": bcp.editar_item(iid, d, _op(request))})
    except bcp.ErrorBCP as e:
        return JSONResponse({"ok": False, "salida": str(e)}, status_code=400)


@r.get("/bcp/item/{iid:int}/operacion-libre")
def item_operacion_libre(iid: int, op: str = ""):
    libre = bcp.operacion_libre(op, iid)
    if not libre:
        return JSONResponse({"ok": False, "salida": "No hay un dígito libre (0-9) para esa operación; corrígela a mano."})
    return JSONResponse({"ok": True, "operacion": libre})


@r.get("/bcp/factura/{fid:int}.json")
def factura_json(fid: int):
    return JSONResponse(bcp.factura_json(fid))


# ---------------------------------------------------------------- Calendario de recaudación
@r.get("/bcp/calendario", response_class=HTMLResponse)
def calendario(request: Request, mes: str = "", d: str = ""):
    hoy = date.today()
    try:
        y, m = (int(x) for x in (mes or hoy.strftime("%Y-%m")).split("-")[:2])
        primero = date(y, m, 1)
    except ValueError:
        primero = hoy.replace(day=1)
    ult = calendar.monthrange(primero.year, primero.month)[1]
    dias = {x["d"].day: x for x in filas(
        # un mismo cobro puede venir en varios archivos (CREP y CDPG del mismo día, o un archivo vuelto a subir):
        # se cuenta UNA vez por operación BCP + factura, con su mejor estado (pagado > ya procesado > pendiente > error)
        "SELECT d, SUM(monto) total, SUM(ex) nuevos, SUM(ya) ya, SUM(er) errores, SUM(pe) pendientes, SUM(exc) exceso, COUNT(*) cnt FROM ("
        " SELECT DATE(MIN(pagado)) d, MAX(monto) monto, MAX(estado='exito') ex, IF(MAX(estado='exito'), 0, MAX(estado='ya_procesado')) ya,"
        " IF(MAX(estado IN ('exito','ya_procesado','pendiente')), 0, MAX(estado LIKE 'err\\_%')) er,"
        " IF(MAX(estado IN ('exito','ya_procesado')), 0, MAX(estado='pendiente')) pe, MAX(exceso) exc"
        " FROM iw_bcp_item WHERE pagado >= :a AND pagado < DATE_ADD(:b, INTERVAL 1 DAY) GROUP BY operacion, factura_id) u GROUP BY d",
        a=primero, b=primero.replace(day=ult))}
    semanas, fila_ = [], [None] * ((primero.weekday() + 1) % 7)
    for n in range(1, ult + 1):
        fila_.append({"n": n, **(dias.get(n) or {})})
        if len(fila_) == 7:
            semanas.append(fila_)
            fila_ = []
    if fila_:
        semanas.append(fila_ + [None] * (7 - len(fila_)))
    ant = (primero.replace(day=1) - __import__("datetime").timedelta(days=1)).strftime("%Y-%m")
    sig = (primero.replace(day=ult) + __import__("datetime").timedelta(days=1)).strftime("%Y-%m")
    if d:
        sel = d
    elif (hoy.year, hoy.month) == (primero.year, primero.month):
        sel = hoy.isoformat()
    else:
        sel = primero.replace(day=max(dias)).isoformat() if dias else primero.isoformat()
    return _pagina(request, "bcp_calendario.html", pest="calendario", semanas=semanas, primero=primero, ant=ant, sig=sig, sel=sel,
                   meses=["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
                          "Noviembre", "Diciembre"], estados=bcp.ESTADOS)


@r.get("/bcp/calendario/dia.json")
def calendario_dia(d: str):
    try:
        dia = date.fromisoformat(d)
    except ValueError:
        return JSONResponse({"items": [], "res": bcp.resumen([])})
    todos = filas("SELECT * FROM iw_bcp_item WHERE pagado >= :a AND pagado < DATE_ADD(:a, INTERVAL 1 DAY) ORDER BY pagado", a=dia)
    rango = {"exito": 0, "ya_procesado": 1, "pendiente": 2}
    unicos = {}
    for x in todos:  # una vez por operación BCP + factura (el mismo cobro puede venir en varios archivos)
        k = (x["operacion"], x["factura_id"])
        if k not in unicos or rango.get(x["estado"], 3) < rango.get(unicos[k]["estado"], 3):
            unicos[k] = x
    items = [bcp._fmt(x) for x in unicos.values()]
    return JSONResponse({"items": items, "res": bcp.resumen(items)})


# ---------------------------------------------------------------- Generar archivo CREP
def _deudas_filtradas(q) -> list[dict]:
    """Todas las facturas no pagadas (de la primera a la última); filtros opcionales: fechas de emisión, router y estado."""
    r_ = q.get("router") or ""
    d = bcp.deudas(int(r_) if r_.isdigit() else 0, q.get("estado") or "")
    desde, hasta = q.get("desde") or "", q.get("hasta") or ""
    if desde:
        d = [x for x in d if x["emitido"].isoformat() >= desde]
    if hasta:
        d = [x for x in d if x["emitido"].isoformat() <= hasta]
    return d


@r.get("/bcp/crep-generar", response_class=HTMLResponse)
def crep(request: Request):
    q = request.query_params
    d = _deudas_filtradas(q)
    res = {"n": len(d), "monto": sum(x["monto"] for x in d), "mora": sum(x["mora"] for x in d), "con_mora": sum(1 for x in d if x["mora"]),
           "clientes": len({x["codigo"] for x in d})}
    historial = filas("SELECT c.id, c.nombre, c.registros, c.total, c.mora, c.creado, COALESCE(NULLIF(g.nombre,''), g.username) por "
                      "FROM iw_bcp_crep c LEFT JOIN login g ON g.id=c.operador ORDER BY c.id DESC LIMIT 50")
    cond = bcp.COND_ESTADO.get(q.get("estado") or "", bcp.COND_ESTADO[""])
    rango = fila(f"SELECT MIN(f.emitido) a, MAX(f.emitido) b FROM facturas f WHERE f.total > 0 AND {cond}") or {}
    routers = filas("SELECT id, nodo FROM server ORDER BY id")
    return _pagina(request, "bcp_crep.html", pest="crep", deudas=d, res=res, q=q, historial=historial, aj=bcp.ajustes(),
                   etiquetas=bcp.AJUSTES, rango=rango, routers=routers, estados_f=bcp.ESTADOS_FACTURA)


@r.post("/bcp/crep-generar")
async def crep_generar(request: Request):
    f = await request.form()
    d = _deudas_filtradas(f)
    try:
        contenido, info = bcp.generar_crep(d)
    except bcp.ErrorBCP as e:
        return _ir("/bcp/crep-generar", error=str(e))
    nombre = "CREP" + date.today().strftime("%m%d") + ".txt"
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_bcp_crep (nombre, registros, total, mora, sha256, contenido, operador) VALUES (:n,:r,:t,:m,:s,:c,:o)"),
                  {"n": nombre, "r": info["registros"], "t": info["total"], "m": info["mora"], "s": info["sha256"],
                   "c": contenido.encode("ascii"), "o": _op(request)})
    from . import crud
    crud.log(0, _op(request), f"Pagos BCP: CREP generado {nombre} ({info['registros']} facturas, S/ {info['total']:.2f})")
    return Response(contenido.encode("ascii"), media_type="text/plain", headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@r.get("/bcp/crep/{cid:int}")
def crep_descargar(cid: int):
    x = fila("SELECT nombre, contenido FROM iw_bcp_crep WHERE id=:i", i=cid)
    if not x:
        return _ir("/bcp/crep-generar", error="Archivo no encontrado")
    return Response(bytes(x["contenido"]), media_type="text/plain", headers={"Content-Disposition": f'attachment; filename="{x["nombre"]}"'})


@r.post("/bcp/ajustes")
async def ajustes(request: Request):
    bcp.guardar_ajustes(dict(await request.form()))
    return _ir("/bcp/crep-generar", ok="Ajustes del BCP guardados")
