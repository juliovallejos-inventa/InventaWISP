"""Finanzas (resto de submenús de MikroWISP): Pagos masivos, Otros Ingresos & Egresos,
Reportes de pago (portal), Estadísticas, y acciones sobre facturas/pagos (anular factura,
eliminar pago, factura libre)."""
import csv
import io
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import text

from . import crud, pagos
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
         "Noviembre", "Diciembre"]


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    q = (sep + "ok=" + quote(ok)) if ok else ((sep + "error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


def _op(request):
    return int(request.state.op["id"])


# ---------------------------------------------------------------- Estadísticas
@r.get("/finanzas/estadisticas")
def estadisticas(request: Request, ano: int = 0, pop: int = 0):
    ano = ano or date.today().year
    cond_o, cond_g, p = "", "", {"a": ano}
    if pop:
        cond_o = "AND EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=o.idcliente AND s.nodo=:pop)"
        cond_g = "AND g.idnodo=:pop"
        p["pop"] = pop
    cob = {r_["m"]: r_ for r_ in filas(f"SELECT MONTH(o.fecha_pago) m, SUM(o.cobrado) cobrado, SUM(o.comision) comision "
                                        f"FROM operaciones o WHERE YEAR(o.fecha_pago)=:a {cond_o} GROUP BY m", **p)}
    gas = {r_["m"]: r_ for r_ in filas(f"SELECT MONTH(g.fecha) m, SUM(CASE WHEN g.tipo='ingreso' THEN g.monto ELSE 0 END) ing, "
                                        f"SUM(CASE WHEN g.tipo<>'ingreso' THEN g.monto ELSE 0 END) egr FROM gastos g "
                                        f"WHERE YEAR(g.fecha)=:a {cond_g} GROUP BY m", **p)}
    lista, tot = [], {k: Decimal(0) for k in ("cobrado", "comision", "ingresos", "egresos", "bruto", "neto")}
    for m in range(1, 13):
        c, g = cob.get(m, {}), gas.get(m, {})
        x = {"n": m, "mes": MESES[m], "cobrado": Decimal(c.get("cobrado") or 0), "comision": Decimal(c.get("comision") or 0),
             "ingresos": Decimal(g.get("ing") or 0), "egresos": Decimal(g.get("egr") or 0)}
        x["bruto"] = x["cobrado"] + x["ingresos"]
        x["neto"] = x["bruto"] - x["comision"] - x["egresos"]
        x["total_op"] = valor("SELECT COUNT(*) FROM operaciones WHERE YEAR(fecha_pago)=:a AND MONTH(fecha_pago)=:m", a=ano, m=m)
        for k in tot:
            tot[k] += x[k]
        lista.append(x)
    anos = [x["a"] for x in filas("SELECT DISTINCT YEAR(fecha_pago) a FROM operaciones WHERE fecha_pago>'2000-01-01' ORDER BY a DESC")]
    pops = filas("SELECT id, nodo FROM server ORDER BY id")
    filtros = ('<label>Router <select class="f" name="pop"><option value="0">Todos los Router</option>' +
               "".join(f'<option value="{x["id"]}" {"selected" if x["id"] == pop else ""}>{x["nodo"]}</option>' for x in pops) +
               '</select></label><label>Año <select class="f" name="ano">' +
               "".join(f'<option {"selected" if a == ano else ""}>{a}</option>' for a in anos) + "</select></label>")
    mx = max([x["cobrado"] for x in lista] + [1])
    barras = "".join(f'<div style="flex:1;text-align:center"><div style="height:160px;display:flex;align-items:flex-end;justify-content:center">'
                     f'<div title="S/. {x["cobrado"]:,.2f}" style="width:70%;background:#348fe2;border-radius:2px 2px 0 0;height:{int(160 * x["cobrado"] / mx)}px"></div></div>'
                     f'<small>{x["mes"][:3]}</small></div>' for x in lista)
    pie = (f'<div class="panel" style="margin-top:20px"><div class="panel-cab">Cobrado por mes {ano}</div>'
           f'<div class="panel-cuerpo" style="display:flex;gap:4px">{barras}</div></div>'
           f'<table class="t oscura" style="max-width:820px;margin:10px auto 0"><tr><th class="c">Cobrado</th><th class="c">Comisión</th>'
           f'<th class="c">Ingresos</th><th class="c">Egresos</th><th class="c">Bruto</th><th class="c">Neto</th></tr><tr>' +
           "".join(f'<td class="c"><b>S/. {tot[k]:,.2f}</b></td>' for k in ("cobrado", "comision", "ingresos", "egresos", "bruto", "neto")) +
           "</tr></table>")
    return _pagina(request, "lista.html", titulo=f"RESUMEN DE TRANSACCIONES {ano}", pk="n", filas=lista, filtros=filtros,
                   columnas=[("n", "#", ""), ("mes", "Mes", ""), ("cobrado", "Cobrado", "soles"), ("comision", "Comisión", "soles"),
                             ("ingresos", "Ingresos", "soles"), ("egresos", "Egresos", "soles"), ("total_op", "Total Op.", "num"),
                             ("bruto", "Bruto", "soles"), ("neto", "Neto", "soles")], pie=pie)


# ---------------------------------------------------------------- Otros ingresos & egresos
def _campos_gasto():
    pops = [("0", "")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    provs = [("0", "")] + [(str(x["id"]), x["proveedor"]) for x in filas("SELECT id, proveedor FROM proveedores ORDER BY proveedor")]
    pops[0] = ("0", "Todos")
    provs[0] = ("0", "Ninguno")
    rec = [("0", "Una sola vez"), ("1", "Diario (Todos los días)"), ("2", "Diario (Lunes - Viernes)"), ("3", "Diario (Lunes -Sábado)"),
           ("4", "Mensual (Según la Fecha de registro)"), ("5", "Anual (Misma Fecha de registro)")]
    return [("", [Campo("tipo", "Tipo", "select", [("ingreso", "Ingreso"), ("egreso", "Egreso")]),
                            Campo("idnodo", "Router", "select", pops), Campo("fecha", "Fecha", "fecha", requerido=True),
                            Campo("monto", "Monto", "numero", requerido=True), Campo("proveedor", "Proveedor", "select", provs),
                            Campo("recurrente", "Recurrente", "select", rec), Campo("referencia", "Referencia"),
                            Campo("adjunto", "Archivo(s) Adjunto(s)", "archivo"),
                            Campo("descripcion", "Detalles", "area", placeholder="Ingrese mas detalles")])]


@r.get("/finanzas/ingresos-egresos")
def gastos(request: Request, tipo: str = "", operador: int = 0, router: int = 0):
    conds, p = ["1=1"], {}
    if tipo:
        conds.append("g.tipo=:t"); p["t"] = tipo
    if operador:
        conds.append("g.idadmin=:o"); p["o"] = operador
    if router:
        conds.append("g.idnodo=:r"); p["r"] = router
    cond = " AND ".join(conds)
    lista = filas(f"SELECT g.id, g.referencia, g.fecha, g.monto, g.tipo, pv.proveedor, l.username operador, sv.nodo router, "
                  f"g.descripcion FROM gastos g LEFT JOIN proveedores pv ON pv.id=g.proveedor LEFT JOIN login l ON l.id=g.idadmin "
                  f"LEFT JOIN server sv ON sv.id=g.idnodo WHERE {cond} ORDER BY g.fecha DESC, g.id DESC LIMIT 500", **p)
    for x in lista:
        x["tipo_color"] = "#00acac" if x["tipo"] == "ingreso" else "#ff5b57"
        x["tipo"] = (x["tipo"] or "").upper()
    filtros = ('<label>Tipo <select class="f" name="tipo"><option value="">Cualquiera</option>' +
               "".join(f'<option value="{v}" {"selected" if v == tipo else ""}>{t}</option>' for v, t in [("ingreso", "Ingresos"), ("egreso", "Egresos")]) +
               "</select></label>" +
               '<label>Operador <select class="f" name="operador"><option value="0">Cualquiera</option>' +
               "".join(f'<option value="{x["id"]}" {"selected" if int(x["id"]) == operador else ""}>{x["username"]}</option>'
                       for x in filas("SELECT id, username FROM login ORDER BY username")) + "</select></label>" +
               '<label>Router <select class="f" name="router"><option value="0">Cualquiera</option>' +
               "".join(f'<option value="{x["id"]}" {"selected" if int(x["id"]) == router else ""}>{x["nodo"]}</option>'
                       for x in filas("SELECT id, nodo FROM server ORDER BY id")) + "</select></label>")
    return _pagina(request, "lista.html", titulo="Ingresos & Egresos", pk="id", filas=lista, filtros=filtros,
                   columnas=[("id", "ID", ""), ("referencia", "Referencia", "link"), ("fecha", "Fecha", "fecha"),
                             ("monto", "Monto", "soles"), ("tipo", "Tipo", "lbl"), ("proveedor", "Proveedor", ""),
                             ("operador", "Operador", ""), ("router", "Router", ""), ("descripcion", "Descripción", "")],
                   url_nuevo="/finanzas/ingresos-egresos/nuevo", url_editar="/finanzas/ingresos-egresos/{id}",
                   url_eliminar="/finanzas/ingresos-egresos/{id}/eliminar")


@r.get("/finanzas/ingresos-egresos/nuevo")
@r.get("/finanzas/ingresos-egresos/{gid:int}")
def gasto_form(request: Request, gid: int = 0):
    v = fila("SELECT * FROM gastos WHERE id=:i", i=gid) if gid else {"fecha": date.today().isoformat(), "tipo": "egreso"}
    if v and not isinstance(v.get("fecha"), str) and v.get("fecha"):
        v["fecha"] = v["fecha"].isoformat()
    return _pagina(request, "form.html", titulo="Movimiento", grupos=_campos_gasto(), valores=v,
                   volver="/finanzas/ingresos-egresos")


@r.post("/finanzas/ingresos-egresos/nuevo")
@r.post("/finanzas/ingresos-egresos/{gid:int}")
async def gasto_guardar(request: Request, gid: int = 0):
    try:
        form = await request.form()
        d = crud.valores_form([c for _, cs in _campos_gasto() for c in cs], form)
        up = form.get("adjunto")
        if up is not None and getattr(up, "filename", ""):
            import os as _os
            carpeta = "/archivos/gastos"
            _os.makedirs(carpeta, exist_ok=True)
            nombre = f"{datetime.now():%Y%m%d%H%M%S}-" + "".join(ch for ch in _os.path.basename(up.filename) if ch.isalnum() or ch in "._-")[:100]
            with open(_os.path.join(carpeta, nombre), "wb") as fh:
                fh.write(await up.read())
            d["archivo"] = nombre
        if not gid:
            d.update(idadmin=_op(request), moneda=1, estado=1)
            d = crud.completar("gastos", d)
        crud.guardar("gastos", "id", gid, d)
    except Exception as e:  # noqa: BLE001
        return _ir(f"/finanzas/ingresos-egresos/{gid or 'nuevo'}", error=str(e))
    return _ir("/finanzas/ingresos-egresos", ok="Movimiento guardado")


@r.post("/finanzas/ingresos-egresos/{gid:int}/eliminar")
def gasto_eliminar(gid: int):
    crud.eliminar("gastos", "id", gid)
    return _ir("/finanzas/ingresos-egresos", ok="Eliminado")


# ---------------------------------------------------------------- Reportes de pago (portal cliente)
@r.get("/finanzas/reportes-pago")
def reportes(request: Request):
    lista = filas("SELECT r.id, u.nombre cliente, r.asunto, r.total, r.fecha, r.transaccion, r.fecha2 enviado, r.estado, "
                  "r.tipo, r.lugar, r.nfactura FROM reporte r LEFT JOIN usuarios u ON u.id=r.idcliente ORDER BY r.id DESC LIMIT 300")
    for x in lista:
        x["estado"] = {0: "PENDIENTE", 1: "APROBADO", 2: "RECHAZADO"}.get(int(x["estado"] or 0), str(x["estado"]))
    return _pagina(request, "lista.html", titulo="Reportes de pago", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("cliente", "Cliente", ""), ("asunto", "Asunto", ""), ("total", "Monto", "soles"),
                             ("fecha", "Fecha pago", "fecha"), ("transaccion", "# Operación", ""), ("enviado", "Enviado", ""),
                             ("tipo", "Tipo pago", ""), ("lugar", "Dscp. pago", ""), ("nfactura", "# Factura", ""),
                             ("estado", "Estado", "lbl")],
                   nota="Aquí llegarán los pagos que los clientes reporten desde el portal (hoy no hay ninguno).")


# ---------------------------------------------------------------- Pagos masivos
@r.get("/finanzas/pagos-masivos")
def masivos(request: Request):
    html = ('<form method="post" enctype="multipart/form-data" class="herr">'
            '<label>Buscar por <select class="f" name="tipo"><option value="cedula">DNI / RUC</option>'
            '<option value="factura">ID Factura</option><option value="cliente">ID Cliente</option></select></label>'
            '<input class="f" type="file" name="archivo" accept=".csv" required>'
            '<label>Forma de pago <select class="f" name="forma">' +
            "".join(f"<option>{f}</option>" for f in pagos.FORMAS) + "</select></label>"
            '<button class="btn prim"><i class="fa-solid fa-play"></i> Revisar</button></form>'
            '<p><a class="btn" href="/finanzas/pagos-masivos/plantilla"><i class="fa-solid fa-download"></i> Descargar Plantilla</a></p>'
            '<p>La plantilla tiene las columnas <b>buscar, monto, operacion, fecha</b> (fecha AAAA-MM-DD). Primero se muestra la '
            'revisión de cada fila y luego confirmas.</p>')
    return _pagina(request, "lista.html", titulo="Registrar pagos Masivos", pk="x", filas=[], columnas=[], pie=html)


@r.get("/finanzas/pagos-masivos/plantilla")
def plantilla():
    return Response("buscar,monto,operacion,fecha\n12345678,59.00,000123,2026-12-01\n", media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="plantilla-pagos-masivos.csv"'})


def _resolver(tipo, buscar):
    if tipo == "factura":
        return filas("SELECT f.id, f.idcliente, f.total, u.nombre FROM facturas f JOIN usuarios u ON u.id=f.idcliente "
                     "WHERE f.id=:b AND f.estado='No pagado'", b=buscar)
    campo = "u.cedula" if tipo == "cedula" else "u.id"
    return filas(f"SELECT f.id, f.idcliente, f.total, u.nombre FROM facturas f JOIN usuarios u ON u.id=f.idcliente "
                 f"WHERE {campo}=:b AND f.estado='No pagado' ORDER BY f.vencimiento, f.id", b=buscar)


@r.post("/finanzas/pagos-masivos")
async def masivos_revisar(request: Request, archivo: UploadFile | None = None):
    form = await request.form()
    tipo, forma = form.get("tipo", "cedula"), form.get("forma", "BCP")
    if form.get("confirmar") == "1":
        hechos, errores = 0, 0
        for linea in (form.get("datos") or "").split("\n"):
            if not linea.strip():
                continue
            cid, fid, oper, fch = linea.split("|")
            try:
                pagos.registrar(int(cid), [int(fid)], forma, oper, datetime.fromisoformat(fch), _op(request))
                hechos += 1
            except Exception:  # noqa: BLE001
                errores += 1
        return _ir("/finanzas/pagos-masivos", ok=f"{hechos} pagos registrados" + (f", {errores} con error" if errores else ""))
    contenido = (await archivo.read()).decode("utf-8-sig", errors="replace")
    filas_ok, revision = [], []
    for i, row in enumerate(csv.DictReader(io.StringIO(contenido)), 2):
        b = (row.get("buscar") or "").strip()
        try:
            monto = Decimal((row.get("monto") or "0").replace(",", "."))
            fch = datetime.fromisoformat((row.get("fecha") or date.today().isoformat()).strip())
        except Exception:  # noqa: BLE001
            revision.append({"fila": i, "buscar": b, "cliente": "", "factura": "", "monto": 0, "res": "Monto o fecha inválidos"})
            continue
        fs = _resolver(tipo, b)
        if not fs:
            revision.append({"fila": i, "buscar": b, "cliente": "", "factura": "", "monto": monto, "res": "Sin facturas pendientes"})
            continue
        f = fs[0]
        res = "Listo" if monto >= Decimal(f["total"]) else f"Monto menor a la factura (S/. {f['total']})"
        revision.append({"fila": i, "buscar": b, "cliente": f["nombre"], "factura": int(f["id"]), "monto": monto, "res": res})
        if res == "Listo":
            filas_ok.append(f"{int(f['idcliente'])}|{int(f['id'])}|{(row.get('operacion') or '').strip()}|{fch.isoformat()}")
    for x in revision:
        x["res_color"] = "#00acac" if x["res"] == "Listo" else "#ff5b57"
    pie = (f'<form method="post"><input type="hidden" name="confirmar" value="1"><input type="hidden" name="tipo" value="{tipo}">'
           f'<input type="hidden" name="forma" value="{forma}"><input type="hidden" name="datos" value="{chr(10).join(filas_ok)}">'
           f'<p style="margin-top:14px"><button class="btn prim" {"disabled" if not filas_ok else ""}>Registrar {len(filas_ok)} pagos</button> '
           f'<a class="btn" href="/finanzas/pagos-masivos">Cancelar</a></p></form>')
    return _pagina(request, "lista.html", titulo="Revisión de pagos masivos", pk="fila", filas=revision, pie=pie,
                   columnas=[("fila", "Fila", ""), ("buscar", "Buscar", ""), ("cliente", "Cliente", ""), ("factura", "Factura", ""),
                             ("monto", "Monto", "soles"), ("res", "Resultado", "lbl")])


# ---------------------------------------------------------------- acciones sobre facturas y pagos
@r.post("/facturas/{fid:int}/anular")
def anular(request: Request, fid: int):
    f = fila("SELECT estado, idcliente FROM facturas WHERE id=:i", i=fid)
    if not f or f["estado"] != "No pagado":
        return _ir(crud.volver_ref(request, f"/facturas/{fid}"), error="Solo se puede anular una factura sin pagar")
    with engine.begin() as c:
        c.execute(text("UPDATE facturas SET estado='anulado' WHERE id=:i"), {"i": fid})
    crud.log(int(f["idcliente"]), _op(request), f"Factura anulada - Nº: {fid}")
    return _ir(crud.volver_ref(request, f"/facturas/{fid}"), ok="Factura anulada")


@r.post("/facturas/{fid:int}/eliminar")
def eliminar_factura(request: Request, fid: int):
    """Eliminar una factura sin pagos (como el botón Eliminar de MikroWISP)."""
    f = fila("SELECT estado, idcliente FROM facturas WHERE id=:i", i=fid)
    if not f:
        return _ir(crud.volver_ref(request, "/facturas"), error="Factura no encontrada")
    if valor("SELECT COUNT(*) FROM operaciones WHERE nfactura=:i", i=fid):
        return _ir(crud.volver_ref(request, "/facturas"), error="La factura tiene pagos: elimina primero el pago")
    with engine.begin() as c:
        c.execute(text("DELETE FROM facturaitems WHERE idfactura=:i"), {"i": fid})
        c.execute(text("DELETE FROM facturas WHERE id=:i"), {"i": fid})
        c.execute(text("UPDATE saldos SET iddestino=0, estado='no cobrado' WHERE iddestino=:i"), {"i": fid})
    crud.log(int(f["idcliente"]), _op(request), f"Factura eliminada - Nº: {fid}")
    return _ir(crud.volver_ref(request, "/facturas"), ok=f"Factura Nº {fid} eliminada")


@r.post("/transacciones/{oid:int}/eliminar")
def eliminar_pago(request: Request, oid: int):
    o = fila("SELECT nfactura, idcliente, cobrado FROM operaciones WHERE id=:i", i=oid)
    if not o:
        return _ir("/transacciones", error="Pago no encontrado")
    with engine.begin() as c:
        c.execute(text("DELETE FROM operaciones WHERE id=:i"), {"i": oid})
        resto = c.execute(text("SELECT COUNT(*) FROM operaciones WHERE nfactura=:f"), {"f": o["nfactura"]}).scalar()
        if not resto:
            c.execute(text("UPDATE facturas SET estado='No pagado', pago='0000-00-00', cobrado=0, forma='' WHERE id=:f"),
                      {"f": o["nfactura"]})
    crud.log(int(o["idcliente"]), _op(request), f"Transacción eliminada (S/. {o['cobrado']}) - Factura: {int(o['nfactura'])}")
    return _ir(crud.volver_ref(request, f"/facturas/{int(o['nfactura'])}"), ok="Pago eliminado; la factura vuelve a estar sin pagar")


@r.get("/facturas/nueva")
def factura_nueva(request: Request, cliente: int = 0, tipo: str = ""):
    c = fila("SELECT id, nombre FROM usuarios WHERE id=:i", i=cliente) if cliente else None
    if tipo == "servicios":
        servs = filas("SELECT descripcion, costo FROM tblservicios WHERE idcliente=:i ORDER BY id", i=cliente) if cliente else []
        grupos = [("Factura de servicios", [Campo("cliente", "ID cliente", "numero", requerido=True),
                                            Campo("vencimiento", "Vencimiento", "fecha", requerido=True)])]
        nota = ("<b>Se facturarán los servicios del cliente:</b><br>" + "<br>".join(
            f"• {s_['descripcion']} — S/. {Decimal(s_['costo'] or 0):,.2f}" for s_ in servs)) if servs else "El cliente no tiene servicios."
        return _pagina(request, "form.html", titulo="Factura de servicios" + (f" · {c['nombre']}" if c else ""), grupos=grupos, nota=nota,
                       valores={"cliente": cliente or "", "vencimiento": date.today().isoformat()}, accion="/facturas/nueva?tipo=servicios",
                       volver=f"/clientes/{cliente}?tab=facturacion" if cliente else "/facturas")
    grupos = [("Factura libre", [Campo("cliente", "ID cliente", "numero", requerido=True),
                                 Campo("descripcion", "Descripción", requerido=True), Campo("monto", "Monto (IGV incluido)", "numero", requerido=True),
                                 Campo("vencimiento", "Vencimiento", "fecha", requerido=True)])]
    return _pagina(request, "form.html", titulo="Nueva factura" + (f" · {c['nombre']}" if c else ""), grupos=grupos,
                   valores={"cliente": cliente or "", "vencimiento": date.today().isoformat()},
                   volver=f"/clientes/{cliente}?tab=facturacion" if cliente else "/facturas")


@r.post("/facturas/nueva")
async def factura_nueva_guardar(request: Request):
    form = await request.form()
    try:
        cid = int(form.get("cliente") or 0)
        de_servicios = request.query_params.get("tipo") == "servicios"
        if de_servicios:
            items = [(x["descripcion"], Decimal(x["costo"] or 0)) for x in
                     filas("SELECT descripcion, costo FROM tblservicios WHERE idcliente=:i ORDER BY id", i=cid)]
        else:
            items = [(form.get("descripcion"), Decimal(form.get("monto") or "0"))]
        monto = sum((m for _, m in items), Decimal(0))
        if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid) or monto <= 0:
            raise ValueError("Cliente o monto no válido" + (" (¿el cliente tiene servicios con costo?)" if de_servicios else ""))
        sub = (monto / Decimal("1.18")).quantize(Decimal("0.01"))
        with engine.begin() as c:
            fid = c.execute(text(
                "INSERT INTO facturas (legal, idcliente, emitido, vencimiento, pago, total, forma, estado, tipo, cobrado, "
                "iva_igv, sub_total, impuesto, saldo, moneda) VALUES (0, :c, CURDATE(), :v, '0000-00-00', :t, '', 'No pagado', :tp, 0, "
                ":igv, :sub, 'NO', 0, 1)"), {"c": cid, "v": form.get("vencimiento"), "t": monto, "igv": monto - sub, "sub": sub,
                                              "tp": 2 if de_servicios else 1}).lastrowid
            for d_, m_ in items:
                c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, "
                               "impuesto911, clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :m, 0, 1, 18, 0, 0, '', 0, 0)"),
                          {"f": fid, "d": d_, "m": m_})
        crud.log(cid, _op(request), f"Nueva factura {'de servicios' if de_servicios else 'libre'} creada - Nº: {fid}")
    except Exception as e:  # noqa: BLE001
        return _ir("/facturas/nueva", error=str(e))
    return _ir(f"/facturas/{fid}", ok="Factura creada")


# ---------------------------------------------------------------- Editar factura y editar pago
@r.get("/facturas/{fid:int}/editar")
def factura_editar(request: Request, fid: int):
    f = fila("SELECT id, estado, emitido, vencimiento, idcliente FROM facturas WHERE id=:i", i=fid)
    if not f:
        return _ir("/facturas", error="Factura no encontrada")
    items = filas("SELECT id, descripcion, cantidad, impuesto, unidades FROM facturaitems WHERE idfactura=:i ORDER BY id", i=fid)
    filas_html = "".join(
        f"<tr><td><textarea class='f' name='descripcion' rows='1' style='width:100%;height:auto'>{(i['descripcion'] or '').replace('<', '&lt;')}</textarea></td>"
        f"<td><input class='f' name='costo' value='{i['cantidad']}' style='width:100px' oninput='tot()'></td>"
        f"<td><input class='f' name='impuesto' value='{i['impuesto']}' style='width:60px'></td>"
        f"<td><input class='f' name='unidad' value='{int(i['unidades'] or 1)}' style='width:60px' oninput='tot()'></td><td class='num tl'></td>"
        f"<td><a href='javascript:;' onclick='this.closest(\"tr\").remove();tot()'><i class='fa-regular fa-trash-can'></i></a></td></tr>" for i in items)
    html = f"""<form method="post"><div class="form-h" style="max-width:520px"><label>Fecha</label><input class="f" type="date" name="emitido" value="{f['emitido']}">
<label>Vencimiento</label><input class="f" type="date" name="vencimiento" value="{f['vencimiento']}"></div>
<table class="t" id="it" style="margin-top:14px"><tr><th>Descripción</th><th>Precio</th><th>Imp %</th><th>Cant.</th><th class="num">Total</th><th></th></tr>{filas_html}</table>
<p><button type="button" class="btn" onclick="linea()"><i class="fa-solid fa-plus"></i> Agregar Línea</button> <b style="float:right">Total: <span id="tt"></span></b></p>
<div style="text-align:center"><button class="btn prim" {'disabled' if f['estado'] != 'No pagado' else ''}><i class="fa-regular fa-floppy-disk"></i> Guardar cambios</button> <a class="btn" href="/facturas/{fid}">Volver</a></div></form>
<script>function tot(){{let s=0;document.querySelectorAll('#it tr').forEach(tr=>{{const c=tr.querySelector('[name=costo]'),u=tr.querySelector('[name=unidad]');if(!c)return;const t=(parseFloat(c.value)||0)*(parseInt(u.value)||1);tr.querySelector('.tl').innerText=t.toFixed(2);s+=t}});document.getElementById('tt').innerText='S/. '+s.toFixed(2)}}
function linea(){{document.getElementById('it').insertAdjacentHTML('beforeend',"<tr><td><textarea class='f' name='descripcion' rows='1' style='width:100%;height:auto'></textarea></td><td><input class='f' name='costo' value='0' style='width:100px' oninput='tot()'></td><td><input class='f' name='impuesto' value='18' style='width:60px'></td><td><input class='f' name='unidad' value='1' style='width:60px' oninput='tot()'></td><td class='num tl'></td><td><a href='javascript:;' onclick='this.closest(\\\"tr\\\").remove();tot()'><i class='fa-regular fa-trash-can'></i></a></td></tr>");tot()}}tot()</script>"""
    nota = "" if f["estado"] == "No pagado" else "Solo se pueden editar facturas sin pagar."
    return _pagina(request, "lista.html", titulo=f"Editar factura Nº {int(fid):08d}", pk="x", filas=[], columnas=[], pie=html, nota=nota)


@r.post("/facturas/{fid:int}/editar")
async def factura_editar_guardar(request: Request, fid: int):
    form = await request.form()
    f = fila("SELECT estado, idcliente FROM facturas WHERE id=:i", i=fid)
    if not f or f["estado"] != "No pagado":
        return _ir(f"/facturas/{fid}", error="Solo se pueden editar facturas sin pagar")
    descs, costos, imps, unis = form.getlist("descripcion"), form.getlist("costo"), form.getlist("impuesto"), form.getlist("unidad")
    total = Decimal(0)
    with engine.begin() as c:
        c.execute(text("DELETE FROM facturaitems WHERE idfactura=:i"), {"i": fid})
        for d_, c_, i_, u_ in zip(descs, costos, imps, unis):
            if not (d_ or "").strip():
                continue
            precio, cant = Decimal(c_ or "0"), int(u_ or 1)
            total += precio * cant
            c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, "
                           "impuesto911, clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :c, 0, :u, :i, 0, 0, '', 0, 0)"),
                      {"f": fid, "d": d_.strip(), "c": precio, "u": cant, "i": Decimal(i_ or "0")})
        sub = (total / Decimal("1.18")).quantize(Decimal("0.01"))
        c.execute(text("UPDATE facturas SET emitido=:e, vencimiento=:v, total=:t, sub_total=:s, iva_igv=:g WHERE id=:i"),
                  {"e": form.get("emitido"), "v": form.get("vencimiento"), "t": total, "s": sub, "g": total - sub, "i": fid})
    crud.log(int(f["idcliente"]), _op(request), f"Factura Editada - Nº: {fid}")
    return _ir(f"/facturas/{fid}", ok="Factura actualizada")


@r.get("/transacciones/{oid:int}/editar")
def pago_editar(request: Request, oid: int):
    o = fila("SELECT * FROM operaciones WHERE id=:i", i=oid)
    if not o:
        return _ir("/transacciones", error="Pago no encontrado")
    fs = pagos.formas()
    grupos = [("Editar pago", [Campo("forma_pago", "Forma de pago", "select", [(x["nombre"], x["nombre"]) for x in fs]),
                               Campo("descripcion_pago", "Detalle forma pago", "select", [("", "")] + [(d, d) for x in fs for d in x["detalles"]]),
                               Campo("fecha_pago", "Fecha & Hora", ayuda="AAAA-MM-DD HH:MM:SS"), Campo("transaccion", "Nº transacción"),
                               Campo("cobrado", "Monto", "numero"), Campo("comision", "Comisión", "numero"), Campo("descripcion", "Notas", "area")])]
    return _pagina(request, "form.html", titulo=f"Editar pago #{int(oid)}", grupos=grupos, valores=o, volver=f"/facturas/{int(o['nfactura'])}")


@r.post("/transacciones/{oid:int}/editar")
async def pago_editar_guardar(request: Request, oid: int):
    form = await request.form()
    o = fila("SELECT nfactura, idcliente FROM operaciones WHERE id=:i", i=oid)
    campos = ["forma_pago", "descripcion_pago", "fecha_pago", "transaccion", "cobrado", "comision", "descripcion"]
    d = {k: (form.get(k) or "").strip() for k in campos}
    with engine.begin() as c:
        c.execute(text("UPDATE operaciones SET " + ", ".join(f"{k}=:{k}" for k in campos) + " WHERE id=:i"), {**d, "i": oid})
        c.execute(text("UPDATE facturas SET forma=:f WHERE id=:n"), {"f": d["forma_pago"], "n": o["nfactura"]})
    crud.log(int(o["idcliente"]), _op(request), f"Editar Transacción - Factura: {int(o['nfactura'])}")
    return _ir(f"/facturas/{int(o['nfactura'])}", ok="Pago actualizado")
