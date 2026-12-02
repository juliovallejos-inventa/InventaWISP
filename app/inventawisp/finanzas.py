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
    return [("Movimiento", [Campo("tipo", "Tipo", "select", [("egreso", "Egreso"), ("ingreso", "Ingreso")]),
                            Campo("fecha", "Fecha", "fecha", requerido=True), Campo("monto", "Monto", "numero", requerido=True),
                            Campo("referencia", "Referencia"), Campo("proveedor", "Proveedor", "select", provs),
                            Campo("idnodo", "Router", "select", pops), Campo("descripcion", "Descripción", "area")])]


@r.get("/finanzas/ingresos-egresos")
def gastos(request: Request, tipo: str = ""):
    cond, p = ("g.tipo=:t", {"t": tipo}) if tipo else ("1=1", {})
    lista = filas(f"SELECT g.id, g.referencia, g.fecha, g.monto, g.tipo, pv.proveedor, l.username operador, sv.nodo router, "
                  f"g.descripcion FROM gastos g LEFT JOIN proveedores pv ON pv.id=g.proveedor LEFT JOIN login l ON l.id=g.idadmin "
                  f"LEFT JOIN server sv ON sv.id=g.idnodo WHERE {cond} ORDER BY g.fecha DESC, g.id DESC LIMIT 500", **p)
    for x in lista:
        x["tipo_color"] = "#00acac" if x["tipo"] == "ingreso" else "#ff5b57"
        x["tipo"] = (x["tipo"] or "").upper()
    filtros = ('<label>Tipo <select class="f" name="tipo"><option value="">Cualquiera</option>' +
               "".join(f'<option value="{v}" {"selected" if v == tipo else ""}>{t}</option>' for v, t in [("ingreso", "Ingresos"), ("egreso", "Egresos")]) +
               "</select></label>")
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
        d = crud.valores_form([c for _, cs in _campos_gasto() for c in cs], await request.form())
        if not gid:
            d.update(idadmin=_op(request), moneda=1, estado=1, recurrente=0)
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
    lista = filas("SELECT r.id, u.nombre cliente, r.asunto, r.total, r.fecha, r.transaccion, r.fecha2 enviado, r.estado "
                  "FROM reporte r LEFT JOIN usuarios u ON u.id=r.idcliente ORDER BY r.id DESC LIMIT 300")
    for x in lista:
        x["estado"] = {0: "PENDIENTE", 1: "APROBADO", 2: "RECHAZADO"}.get(int(x["estado"] or 0), str(x["estado"]))
    return _pagina(request, "lista.html", titulo="Reportes de pago", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("cliente", "Cliente", ""), ("asunto", "Asunto", ""), ("total", "Monto", "soles"),
                             ("fecha", "Fecha pago", "fecha"), ("transaccion", "# Operación", ""), ("enviado", "Enviado", ""),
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
        return _ir(f"/facturas/{fid}", error="Solo se puede anular una factura sin pagar")
    with engine.begin() as c:
        c.execute(text("UPDATE facturas SET estado='anulado' WHERE id=:i"), {"i": fid})
    crud.log(int(f["idcliente"]), _op(request), f"Factura anulada - Nº: {fid}")
    return _ir(f"/facturas/{fid}", ok="Factura anulada")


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
    return _ir(f"/facturas/{int(o['nfactura'])}", ok="Pago eliminado; la factura vuelve a estar sin pagar")


@r.get("/facturas/nueva")
def factura_nueva(request: Request, cliente: int = 0):
    c = fila("SELECT id, nombre FROM usuarios WHERE id=:i", i=cliente) if cliente else None
    grupos = [("Factura libre", [Campo("cliente", "ID cliente", "numero", requerido=True),
                                 Campo("descripcion", "Descripción", requerido=True), Campo("monto", "Monto (IGV incluido)", "numero", requerido=True),
                                 Campo("vencimiento", "Vencimiento", "fecha", requerido=True)])]
    return _pagina(request, "form.html", titulo="Nueva factura" + (f" · {c['nombre']}" if c else ""), grupos=grupos,
                   valores={"cliente": cliente or "", "vencimiento": date.today().isoformat()}, volver="/facturas")


@r.post("/facturas/nueva")
async def factura_nueva_guardar(request: Request):
    form = await request.form()
    try:
        cid = int(form.get("cliente") or 0)
        monto = Decimal(form.get("monto") or "0")
        if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid) or monto <= 0:
            raise ValueError("Cliente o monto no válido")
        sub = (monto / Decimal("1.18")).quantize(Decimal("0.01"))
        with engine.begin() as c:
            fid = c.execute(text(
                "INSERT INTO facturas (legal, idcliente, emitido, vencimiento, pago, total, forma, estado, tipo, cobrado, "
                "iva_igv, sub_total, impuesto, saldo, moneda) VALUES (0, :c, CURDATE(), :v, '0000-00-00', :t, '', 'No pagado', 1, 0, "
                ":igv, :sub, 'NO', 0, 1)"), {"c": cid, "v": form.get("vencimiento"), "t": monto, "igv": monto - sub, "sub": sub}).lastrowid
            c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, "
                           "impuesto911, clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :m, 0, 1, 18, 0, 0, '', 0, 0)"),
                      {"f": fid, "d": form.get("descripcion"), "m": monto})
        crud.log(cid, _op(request), f"Nueva factura libre creada - Nº: {fid}")
    except Exception as e:  # noqa: BLE001
        return _ir("/facturas/nueva", error=str(e))
    return _ir(f"/facturas/{fid}", ok="Factura creada")
