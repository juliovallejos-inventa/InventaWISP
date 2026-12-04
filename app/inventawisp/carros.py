"""Módulo Carros (control vehicular) nativo de InventaWISP, como Pagos BCP: mismo menú, estilo, usuarios y permisos.

Reemplaza al sistema PHP «Control Vehicular» (carros.inventa.red). Datos en las tablas iw_car_* (carros_db) y archivos
en /archivos/carros. Permisos: Ajustes › Gestión de personal › Carros (llaves modulos/carros/*, ver permisos.CARROS).
"""
import csv
import io
import os
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import text

from . import carros_db as cdb
from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()
BASE = "/carros"


# ---------------------------------------------------------------- utilidades
def _pagina(request, nombre, **ctx):
    from .main import pagina
    cdb.tablas()
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


def _op(request) -> int:
    return int(request.state.op["id"])


def _puede(request, permiso: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, "modulos/carros/" + permiso.replace(".", "_"))


def _dec(v) -> Decimal:
    try:
        return Decimal(str(v or "0").replace(",", "").strip() or "0").quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError("Monto no válido") from None


def _fecha(v, defecto=None):
    v = (v or "").strip()[:10]
    if not v:
        return defecto
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise ValueError(f"Fecha no válida: {v}") from None


def _aviso_dias() -> int:
    try:
        return max(1, int(cdb.ajuste("aviso_dias", "30")))
    except ValueError:
        return 30


def _subir(up, carpeta: str) -> str:
    """Guarda un archivo subido en /archivos/carros/<carpeta>/ y devuelve la ruta relativa ('' si no hay archivo)."""
    if up is None or not getattr(up, "filename", ""):
        return ""
    ext = os.path.splitext(up.filename)[1].lower()
    if ext not in (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif"):
        raise ValueError("Solo se permiten PDF o imágenes (JPG, PNG, WEBP)")
    datos = up.file.read()
    if len(datos) > 20 * 1024 * 1024:
        raise ValueError("El archivo supera 20 MB")
    os.makedirs(os.path.join(cdb.ARCHIVOS, carpeta), exist_ok=True)
    nombre = f"{datetime.now():%Y%m%d%H%M%S}{os.urandom(4).hex()}{ext}"
    with open(os.path.join(cdb.ARCHIVOS, carpeta, nombre), "wb") as fh:
        fh.write(datos)
    return f"{carpeta}/{nombre}"


def _link_archivo(ruta: str, texto: str = "") -> str:
    if not ruta:
        return ""
    ic = "fa-regular fa-file-pdf" if ruta.lower().endswith(".pdf") else "fa-regular fa-image"
    return f'<a href="{BASE}/archivo/{quote(ruta)}" target="_blank" title="Ver archivo"><i class="{ic}"></i>{(" " + texto) if texto else ""}</a>'


def _vigencia(vence) -> tuple[str, str, int | None]:
    """(estado, color, días) de un documento/licencia según su vencimiento."""
    if not vence:
        return "Sin registro", "#8a96a3", None
    dias = (vence - date.today()).days
    if dias < 0:
        return "Vencido", "#ff5b57", dias
    if dias <= _aviso_dias():
        return "Próximo a vencer", "#f59c1a", dias
    return "Vigente", "#00acac", dias


def _lbl(txt, color):
    return f'<span class="lbl" style="background:{color}">{txt}</span>'


COLOR_ESTADO = {"Activo": "#00acac", "Inactivo": "#8a96a3", "En taller": "#f59c1a", "En mantenimiento": "#348fe2", "Dado de baja": "#ff5b57",
                "Pendiente": "#f59c1a", "Realizado": "#00acac", "Cancelado": "#8a96a3", "Anulado": "#ff5b57"}


def _opciones(sql, vacio=None, **p):
    xs = [(str(x["id"]), x["nombre"]) for x in filas(sql, **p)]
    return ([("", vacio)] if vacio is not None else []) + xs


def _vehiculos_opc(vacio="— Seleccionar —"):
    return [("", vacio)] + [(str(x["id"]), f'{x["placa"]} · {x["marca"]} {x["modelo"]}')
                            for x in filas("SELECT id, placa, marca, modelo FROM iw_car_vehiculos WHERE estado<>'Dado de baja' ORDER BY placa")]


def _rango(desde: str, hasta: str):
    hoy = date.today()
    d = _fecha(desde, hoy.replace(day=1))
    h = _fecha(hasta, (hoy.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1))
    return d, h


def _barra_fechas(url, desde, hasta, extra=""):
    return (f'<form class="grupo" style="margin:0" onchange="this.submit()" action="{url}">{extra}<input class="f" type="date" name="desde" value="{desde}">'
            f'<span class="al">al</span><input class="f" type="date" name="hasta" value="{hasta}"></form>')


_TABS = [("", "Panel", "fa-solid fa-gauge", "dashboard.view"), ("/kpi", "KPI", "fa-solid fa-chart-line", "kpi.view"), ("/vehiculos", "Vehículos", "fa-solid fa-car", "vehicles.view"),
         ("/choferes", "Choferes", "fa-solid fa-id-card", "drivers.view"), ("/mantenimiento", "Mantenimiento", "fa-solid fa-screwdriver-wrench", "maintenance.view"),
         ("/caja", "Caja", "fa-solid fa-cash-register", "income.view"), ("/gastos", "Gastos", "fa-solid fa-receipt", "expenses.view"),
         ("/reportes", "Reportes", "fa-solid fa-chart-column", "reports.view"), ("/catalogos", "Catálogos y ajustes", "fa-solid fa-sliders", "catalogs.manage")]


def _tabs(request) -> str:
    ruta = request.url.path.rstrip("/")
    out = []
    for u, n, i, p in _TABS:
        if _puede(request, p):
            on = ruta == BASE + u if not u else ruta.startswith(BASE + u)
            out.append(f'<a href="{BASE}{u}" class="{"on" if on else ""}"><i class="{i}"></i> {n}</a>')
    return '<div class="ptabs" style="margin-bottom:14px;flex-wrap:wrap">' + "".join(out) + "</div>"


def _audit(op, texto):
    crud.log(0, op, "Carros: " + texto)


# ---------------------------------------------------------------- panel
@r.get(BASE)
@r.get(BASE + "/")
def panel(request: Request):
    cdb.tablas()
    hoy = date.today()
    av = _aviso_dias()
    est = {x["estado"]: int(x["n"]) for x in filas("SELECT estado, COUNT(*) n FROM iw_car_vehiculos GROUP BY estado")}
    ing = valor("SELECT COALESCE(SUM(monto),0) FROM iw_car_ingresos WHERE estado='Activo'") or 0
    gas = valor("SELECT COALESCE(SUM(monto),0) FROM iw_car_gastos WHERE estado='Activo'") or 0
    mes_i = valor("SELECT COALESCE(SUM(monto),0) FROM iw_car_ingresos WHERE estado='Activo' AND fecha>=:d", d=hoy.replace(day=1)) or 0
    mes_g = valor("SELECT COALESCE(SUM(monto),0) FROM iw_car_gastos WHERE estado='Activo' AND fecha>=:d", d=hoy.replace(day=1)) or 0
    alertas = []
    # último documento de cada vehículo y tipo
    for x in filas("SELECT d.vehiculo_id, v.placa, d.tipo, MAX(d.vence) vence FROM iw_car_documentos d JOIN iw_car_vehiculos v ON v.id=d.vehiculo_id "
                   "WHERE v.estado<>'Dado de baja' GROUP BY d.vehiculo_id, v.placa, d.tipo"):
        e, c, dias = _vigencia(x["vence"])
        if e != "Vigente":
            alertas.append({"vid": x["vehiculo_id"], "placa": x["placa"], "tipo": "SOAT" if x["tipo"] == "SOAT" else "Revisión técnica",
                            "vence": x["vence"], "estado": e, "color": c, "dias": dias})
    for x in filas("SELECT m.vehiculo_id, v.placa, m.titulo, m.estimado FROM iw_car_mantenimientos m JOIN iw_car_vehiculos v ON v.id=m.vehiculo_id "
                   "WHERE m.estado='Pendiente' AND m.eliminado IS NULL AND m.estimado <= :l", l=hoy + timedelta(days=av)):
        e, c, dias = _vigencia(x["estimado"])
        alertas.append({"vid": x["vehiculo_id"], "placa": x["placa"], "tipo": "Mantenimiento: " + x["titulo"], "vence": x["estimado"],
                        "estado": e, "color": c, "dias": dias})
    for x in filas("SELECT id, nombre, licencia_vence FROM iw_car_choferes WHERE estado='Activo' AND licencia_vence IS NOT NULL AND licencia_vence <= :l",
                   l=hoy + timedelta(days=av)):
        e, c, dias = _vigencia(x["licencia_vence"])
        alertas.append({"vid": 0, "placa": x["nombre"], "tipo": "Licencia de conducir", "vence": x["licencia_vence"], "estado": e, "color": c, "dias": dias})
    alertas.sort(key=lambda a: a["dias"] if a["dias"] is not None else 9999)
    ult_g = filas("SELECT g.id, g.fecha, g.monto, g.descripcion, c.nombre categoria, v.placa FROM iw_car_gastos g LEFT JOIN iw_car_categorias c ON c.id=g.categoria_id "
                  "LEFT JOIN iw_car_vehiculos v ON v.id=g.vehiculo_id WHERE g.estado='Activo' ORDER BY g.fecha DESC, g.id DESC LIMIT 8")
    ult_i = filas("SELECT id, fecha, monto, concepto, medio FROM iw_car_ingresos WHERE estado='Activo' ORDER BY fecha DESC, id DESC LIMIT 8")
    por_cat = filas("SELECT c.nombre, SUM(g.monto) t FROM iw_car_gastos g JOIN iw_car_categorias c ON c.id=g.categoria_id WHERE g.estado='Activo' "
                    "AND g.fecha>=:d GROUP BY c.nombre ORDER BY t DESC LIMIT 8", d=hoy.replace(day=1))
    return _pagina(request, "carros_panel.html", tabs=_tabs(request), est=est, total=sum(est.values()), ing=ing, gas=gas, saldo=Decimal(ing) - Decimal(gas),
                   mes_i=mes_i, mes_g=mes_g, alertas=alertas, aviso=av, ult_g=ult_g, ult_i=ult_i, por_cat=por_cat,
                   puede=lambda p: _puede(request, p))


# ---------------------------------------------------------------- vehículos
def _campos_vehiculo(nuevo: bool):
    chof = _opciones("SELECT id, nombre FROM iw_car_choferes WHERE estado='Activo' ORDER BY nombre", "— Sin chofer —")
    tipos = [(t, t) for t in cdb.TIPOS_VEHICULO] + [(x["tipo"], x["tipo"]) for x in filas("SELECT DISTINCT tipo FROM iw_car_vehiculos WHERE tipo<>''")
                                                    if x["tipo"] not in cdb.TIPOS_VEHICULO]
    cs = [Campo("placa", "Placa", requerido=True, placeholder="ABC123", nota="Se guarda en mayúsculas y sin espacios"),
          Campo("marca", "Marca", requerido=True), Campo("modelo", "Modelo", requerido=True), Campo("anio", "Año", "numero"),
          Campo("color", "Color"), Campo("serie", "Nº de serie / VIN"), Campo("tipo", "Tipo de vehículo", "select", [("", "—")] + tipos),
          Campo("propiedad", "Propiedad", "select", [("Propio", "Propio"), ("Alquilado", "Alquilado")]),
          Campo("chofer_id", "Chofer asignado", "select", chof), Campo("registrado", "Fecha de registro", "fecha")]
    if nuevo:
        cs.append(Campo("estado", "Estado", "select", [(e, e) for e in cdb.ESTADOS_VEHICULO]))
    return cs + [Campo("observaciones", "Observaciones", "area"), Campo("foto", "Foto o tarjeta de propiedad", "archivo", placeholder="image/*,.pdf")]


@r.get(BASE + "/vehiculos")
def vehiculos(request: Request, estado: str = ""):
    cdb.tablas()
    cond, p = ("WHERE v.estado=:e", {"e": estado}) if estado else ("", {})
    lista = filas("SELECT v.*, ch.nombre chofer, (SELECT MAX(vence) FROM iw_car_documentos d WHERE d.vehiculo_id=v.id AND d.tipo='SOAT') soat, "
                  "(SELECT MAX(vence) FROM iw_car_documentos d WHERE d.vehiculo_id=v.id AND d.tipo='REVISION') revision, "
                  "(SELECT COALESCE(SUM(monto),0) FROM iw_car_gastos g WHERE g.vehiculo_id=v.id AND g.estado='Activo') gastado "
                  f"FROM iw_car_vehiculos v LEFT JOIN iw_car_choferes ch ON ch.id=v.chofer_id {cond} ORDER BY v.placa", **p)
    for x in lista:
        x["placa_h"] = f'<a href="{BASE}/vehiculos/{x["id"]}"><b>{x["placa"]}</b></a>'
        x["vehiculo"] = f'{x["marca"]} {x["modelo"]}' + (f' ({x["anio"]})' if x["anio"] else "")
        x["estado_h"] = _lbl(x["estado"], COLOR_ESTADO.get(x["estado"], "#8a96a3"))
        for k in ("soat", "revision"):
            e, c, dias = _vigencia(x[k])
            x[k + "_h"] = (f'{x[k]:%d/%m/%Y} ' + _lbl(e, c)) if x[k] else _lbl("Sin registro", "#8a96a3")
    tarjetas = [{"titulo": "Vehículos", "valor": len(lista), "clase": "bg-azul", "icono": "fa-solid fa-car"}]
    filtros = '<select class="f" name="estado" onchange="this.form.submit()"><option value="">Todos los estados</option>' + "".join(
        f'<option {"selected" if e == estado else ""}>{e}</option>' for e in cdb.ESTADOS_VEHICULO) + "</select>"
    return _pagina(request, "lista.html", antes=_tabs(request), titulo="Vehículos", encabezado="Vehículos", miga="Carros / Vehículos", pk="id", filas=lista,
                   columnas=[("placa_h", "Placa", "html"), ("vehiculo", "Vehículo", ""), ("tipo", "Tipo", ""), ("propiedad", "Propiedad", ""),
                             ("chofer", "Chofer", ""), ("soat_h", "SOAT", "html"), ("revision_h", "Revisión técnica", "html"),
                             ("gastado", "Gastos", "soles"), ("estado_h", "Estado", "html")],
                   url_nuevo=BASE + "/vehiculos/nuevo" if _puede(request, "vehicles.create") else "", modal_tam="lg",
                   acciones=[{"url": BASE + "/vehiculos/{id}", "titulo": "Ver ficha", "icono": "fa-regular fa-eye"}], filtros=filtros, tarjetas=tarjetas)


@r.get(BASE + "/vehiculos/nuevo")
@r.get(BASE + "/vehiculos/{vid:int}/editar")
def vehiculo_form(request: Request, vid: int = 0):
    cdb.tablas()
    v = fila("SELECT * FROM iw_car_vehiculos WHERE id=:i", i=vid) if vid else {"propiedad": "Propio", "estado": "Activo", "registrado": date.today().isoformat()}
    if v and v.get("registrado") and not isinstance(v["registrado"], str):
        v["registrado"] = v["registrado"].isoformat()
    nota = ("Foto actual: " + _link_archivo(v["foto"], "ver")) if vid and v and v.get("foto") else ""
    return _pagina(request, "form.html", titulo="Editar vehículo" if vid else "Nuevo vehículo", grupos=[("", _campos_vehiculo(not vid))],
                   valores=v, volver=f"{BASE}/vehiculos/{vid}" if vid else BASE + "/vehiculos", dos_col=True, ancho=["observaciones"],
                   boton="Guardar", nota=nota)


@r.post(BASE + "/vehiculos/nuevo")
@r.post(BASE + "/vehiculos/{vid:int}/editar")
async def vehiculo_guardar(request: Request, vid: int = 0):
    form = await request.form()
    try:
        cs = _campos_vehiculo(not vid)
        d = crud.valores_form(cs, form)
        d["placa"] = "".join((d.get("placa") or "").upper().split()).replace("-", "")
        if not d["placa"] or not d.get("marca") or not d.get("modelo"):
            raise ValueError("Placa, marca y modelo son obligatorios")
        if valor("SELECT COUNT(*) FROM iw_car_vehiculos WHERE placa=:p AND id<>:i", p=d["placa"], i=vid):
            raise ValueError(f"La placa {d['placa']} ya está registrada")
        d["anio"] = int(d["anio"]) if str(d.get("anio") or "").strip() else None
        d["chofer_id"] = int(d["chofer_id"]) if d.get("chofer_id") else None
        d["registrado"] = _fecha(d.get("registrado"), date.today())
        foto = _subir(form.get("foto"), "vehicles")
        if foto:
            d["foto"] = foto
        d["actualizado"] = datetime.now()
        if vid:
            antes = fila("SELECT chofer_id FROM iw_car_vehiculos WHERE id=:i", i=vid)
            crud.guardar("iw_car_vehiculos", "id", vid, d)
            _audit(_op(request), f"vehículo {d['placa']} editado" + (" (cambio de chofer)" if antes and antes["chofer_id"] != d["chofer_id"] else ""))
        else:
            d["creado_por"] = _op(request)
            vid = crud.guardar("iw_car_vehiculos", "id", 0, d)
            with engine.begin() as c:
                c.execute(text("INSERT INTO iw_car_estados (vehiculo_id, antes, despues, motivo, operador) VALUES (:v, NULL, :e, 'Registro inicial', :o)"),
                          {"v": vid, "e": d.get("estado") or "Activo", "o": _op(request)})
            _audit(_op(request), f"vehículo {d['placa']} registrado")
    except ValueError as e:
        return _ir(f"{BASE}/vehiculos/{vid}/editar" if vid else BASE + "/vehiculos/nuevo", error=str(e))
    return _ir(f"{BASE}/vehiculos/{vid}", ok="Vehículo guardado")


@r.get(BASE + "/vehiculos/{vid:int}")
def vehiculo_ficha(request: Request, vid: int):
    cdb.tablas()
    v = fila("SELECT v.*, ch.nombre chofer, ch.licencia_vence, l.nombre registrado_por FROM iw_car_vehiculos v LEFT JOIN iw_car_choferes ch ON ch.id=v.chofer_id "
             "LEFT JOIN login l ON l.id=v.creado_por WHERE v.id=:i", i=vid)
    if not v:
        return _ir(BASE + "/vehiculos", error="Vehículo no encontrado")
    docs = filas("SELECT d.*, l.username operador FROM iw_car_documentos d LEFT JOIN login l ON l.id=d.creado_por WHERE d.vehiculo_id=:i "
                 "ORDER BY d.tipo, d.vence DESC", i=vid)
    vig = {}
    for d in docs:
        d["est"], d["col"], d["dias"] = _vigencia(d["vence"])
        if d["tipo"] not in vig:
            vig[d["tipo"]] = d
    mants = filas("SELECT m.*, l.username operador FROM iw_car_mantenimientos m LEFT JOIN login l ON l.id=m.creado_por WHERE m.vehiculo_id=:i "
                  "AND m.eliminado IS NULL ORDER BY m.estado='Pendiente' DESC, m.estimado DESC", i=vid)
    gastos = filas("SELECT g.*, c.nombre categoria FROM iw_car_gastos g LEFT JOIN iw_car_categorias c ON c.id=g.categoria_id WHERE g.vehiculo_id=:i "
                   "ORDER BY g.fecha DESC, g.id DESC LIMIT 300", i=vid)
    total = sum((Decimal(g["monto"]) for g in gastos if g["estado"] == "Activo"), Decimal(0))
    hist = filas("SELECT e.*, l.username operador FROM iw_car_estados e LEFT JOIN login l ON l.id=e.operador WHERE e.vehiculo_id=:i ORDER BY e.id DESC", i=vid)
    return _pagina(request, "carros_vehiculo.html", tabs=_tabs(request), v=v, docs=docs, vig=vig, mants=mants, gastos=gastos, total=total, hist=hist, base=BASE,
                   estados=cdb.ESTADOS_VEHICULO, color=COLOR_ESTADO, archivo=_link_archivo, puede=lambda p: _puede(request, p),
                   lic=_vigencia(v["licencia_vence"]) if v.get("chofer") else None)


@r.post(BASE + "/vehiculos/{vid:int}/estado")
async def vehiculo_estado(request: Request, vid: int):
    form = await request.form()
    v = fila("SELECT placa, estado FROM iw_car_vehiculos WHERE id=:i", i=vid)
    nuevo = form.get("estado") or ""
    motivo = (form.get("motivo") or "").strip()
    if not v or nuevo not in cdb.ESTADOS_VEHICULO:
        return _ir(f"{BASE}/vehiculos/{vid}", error="Estado no válido")
    if nuevo == v["estado"]:
        return _ir(f"{BASE}/vehiculos/{vid}", error="El vehículo ya está en ese estado")
    if not motivo:
        return _ir(f"{BASE}/vehiculos/{vid}", error="Indica el motivo del cambio de estado")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_car_vehiculos SET estado=:e, actualizado=NOW() WHERE id=:i"), {"e": nuevo, "i": vid})
        c.execute(text("INSERT INTO iw_car_estados (vehiculo_id, antes, despues, motivo, observaciones, operador) VALUES (:v, :a, :d, :m, :o, :op)"),
                  {"v": vid, "a": v["estado"], "d": nuevo, "m": motivo[:255], "o": form.get("observaciones") or "", "op": _op(request)})
    _audit(_op(request), f"vehículo {v['placa']}: {v['estado']} -> {nuevo} ({motivo})")
    return _ir(f"{BASE}/vehiculos/{vid}", ok=f"Estado cambiado a {nuevo}")


@r.post(BASE + "/vehiculos/{vid:int}/eliminar")
def vehiculo_eliminar(request: Request, vid: int):
    v = fila("SELECT placa FROM iw_car_vehiculos WHERE id=:i", i=vid)
    if not v:
        return _ir(BASE + "/vehiculos")
    usado = valor("SELECT (SELECT COUNT(*) FROM iw_car_gastos WHERE vehiculo_id=:i)+(SELECT COUNT(*) FROM iw_car_documentos WHERE vehiculo_id=:i)"
                  "+(SELECT COUNT(*) FROM iw_car_mantenimientos WHERE vehiculo_id=:i)", i=vid)
    if usado:
        return _ir(f"{BASE}/vehiculos/{vid}", error="Tiene gastos, documentos o mantenimientos: cámbialo a «Dado de baja» en vez de eliminarlo")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_car_estados WHERE vehiculo_id=:i"), {"i": vid})
        c.execute(text("DELETE FROM iw_car_vehiculos WHERE id=:i"), {"i": vid})
    _audit(_op(request), f"vehículo {v['placa']} eliminado")
    return _ir(BASE + "/vehiculos", ok="Vehículo eliminado")


# ---------------------------------------------------------------- SOAT y revisión técnica
def _campos_doc():
    return [Campo("tipo", "Documento", "select", [("SOAT", "SOAT"), ("REVISION", "Revisión técnica")]),
            Campo("proveedor", "Proveedor / aseguradora / planta", requerido=True), Campo("numero", "Nº de documento"),
            Campo("inicio", "Inicio de vigencia", "fecha", requerido=True),
            Campo("vence", "Vencimiento", "fecha", nota="Si lo dejas vacío se pone un año después del inicio"),
            Campo("resultado", "Resultado (revisión)", "select", [("", "—"), ("Aprobado", "Aprobado"), ("Observado", "Observado"), ("Desaprobado", "Desaprobado")]),
            Campo("monto", "Importe", "numero", prefijo="S/."), Campo("medio", "Medio de pago (si se crea el gasto)", "select",
                                                                       _opciones("SELECT id, nombre FROM iw_car_medios WHERE estado='Activo' ORDER BY nombre")),
            Campo("crear_gasto", "Crear el gasto automáticamente", "check"), Campo("notas", "Observaciones", "area"),
            Campo("archivo", "Archivo (PDF o imagen)", "archivo", placeholder="image/*,.pdf")]


@r.get(BASE + "/vehiculos/{vid:int}/documento/nuevo")
@r.get(BASE + "/vehiculos/{vid:int}/documento/{did:int}")
def documento_form(request: Request, vid: int, did: int = 0, tipo: str = "SOAT"):
    cdb.tablas()
    v = fila("SELECT placa FROM iw_car_vehiculos WHERE id=:i", i=vid)
    d = fila("SELECT * FROM iw_car_documentos WHERE id=:i AND vehiculo_id=:v", i=did, v=vid) if did else {"tipo": tipo, "inicio": date.today().isoformat()}
    for k in ("inicio", "vence"):
        if d and d.get(k) and not isinstance(d[k], str):
            d[k] = d[k].isoformat()
    cs = _campos_doc()
    if did:
        cs = [c for c in cs if c.nombre not in ("crear_gasto", "medio")]
    return _pagina(request, "form.html", titulo=("Editar" if did else "Registrar") + f" documento · {v['placa'] if v else ''}", grupos=[("", cs)],
                   valores=d, volver=f"{BASE}/vehiculos/{vid}", dos_col=True, ancho=["notas"], boton="Guardar",
                   nota=("Archivo actual: " + _link_archivo(d["archivo"], "ver")) if did and d and d.get("archivo") else "")


@r.post(BASE + "/vehiculos/{vid:int}/documento/nuevo")
@r.post(BASE + "/vehiculos/{vid:int}/documento/{did:int}")
async def documento_guardar(request: Request, vid: int, did: int = 0):
    form = await request.form()
    url = f"{BASE}/vehiculos/{vid}/documento/{did or 'nuevo'}"
    try:
        v = fila("SELECT placa FROM iw_car_vehiculos WHERE id=:i", i=vid)
        if not v:
            raise ValueError("Vehículo no encontrado")
        tipo = "REVISION" if form.get("tipo") == "REVISION" else "SOAT"
        inicio = _fecha(form.get("inicio"))
        if not inicio:
            raise ValueError("Indica el inicio de vigencia")
        try:
            un_anio = inicio.replace(year=inicio.year + 1)
        except ValueError:  # 29 de febrero
            un_anio = date(inicio.year + 1, 2, 28)
        vence = _fecha(form.get("vence")) or un_anio
        if vence <= inicio:
            raise ValueError("El vencimiento debe ser posterior al inicio")
        # no se permiten vigencias que se crucen para el mismo vehículo y tipo
        cruce = fila("SELECT inicio, vence FROM iw_car_documentos WHERE vehiculo_id=:v AND tipo=:t AND id<>:i AND inicio<=:fin AND vence>=:ini LIMIT 1",
                     v=vid, t=tipo, i=did, ini=inicio, fin=vence)
        if cruce:
            raise ValueError(f"Se cruza con otro {('SOAT' if tipo == 'SOAT' else 'revisión')} vigente del {cruce['inicio']:%d/%m/%Y} al {cruce['vence']:%d/%m/%Y}")
        monto = _dec(form.get("monto"))
        d = {"vehiculo_id": vid, "tipo": tipo, "proveedor": (form.get("proveedor") or "").strip()[:100], "numero": (form.get("numero") or "").strip()[:60],
             "inicio": inicio, "vence": vence, "resultado": form.get("resultado") or "", "monto": monto, "notas": form.get("notas") or ""}
        if not d["proveedor"]:
            raise ValueError("Indica el proveedor")
        arch = _subir(form.get("archivo"), "soat" if tipo == "SOAT" else "revisions")
        if arch:
            d["archivo"] = arch
        if did:
            crud.guardar("iw_car_documentos", "id", did, d)
        else:
            d["creado_por"] = _op(request)
            did = crud.guardar("iw_car_documentos", "id", 0, d)
            if form.get("crear_gasto") and monto > 0:
                cat = valor("SELECT id FROM iw_car_categorias WHERE nombre=:n", n="SOAT" if tipo == "SOAT" else "Revisión técnica") or \
                    valor("SELECT id FROM iw_car_categorias ORDER BY id LIMIT 1")
                medio = valor("SELECT nombre FROM iw_car_medios WHERE id=:i", i=int(form.get("medio") or 0)) or ""
                gid = crud.guardar("iw_car_gastos", "id", 0, {
                    "vehiculo_id": vid, "fecha": inicio, "categoria_id": cat, "monto": monto, "medio": medio, "comprobante": d["numero"],
                    "descripcion": f"{'SOAT' if tipo == 'SOAT' else 'Revisión técnica'} {v['placa']} - {d['proveedor']}"[:255], "archivo": arch,
                    "origen_tipo": "documento", "origen_id": did, "creado_por": _op(request)})
                crud.guardar("iw_car_documentos", "id", did, {"gasto_id": gid})
        _audit(_op(request), f"{tipo} de {v['placa']} guardado (vence {vence:%d/%m/%Y})")
    except ValueError as e:
        return _ir(url, error=str(e))
    return _ir(f"{BASE}/vehiculos/{vid}", ok="Documento guardado")


@r.post(BASE + "/vehiculos/{vid:int}/documento/{did:int}/eliminar")
def documento_eliminar(request: Request, vid: int, did: int):
    d = fila("SELECT tipo, gasto_id FROM iw_car_documentos WHERE id=:i AND vehiculo_id=:v", i=did, v=vid)
    if d:
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_car_documentos WHERE id=:i"), {"i": did})
            if d["gasto_id"]:
                c.execute(text("UPDATE iw_car_gastos SET estado='Anulado', motivo_anulado='Documento eliminado', anulado=NOW(), anulado_por=:o WHERE id=:g"),
                          {"g": d["gasto_id"], "o": _op(request)})
        _audit(_op(request), f"documento {d['tipo']} #{did} eliminado")
    return _ir(f"{BASE}/vehiculos/{vid}", ok="Documento eliminado")


# ---------------------------------------------------------------- mantenimiento
def _campos_mant(nuevo: bool):
    cs = [Campo("vehiculo_id", "Vehículo", "select", _vehiculos_opc(), requerido=True),
          Campo("tipo", "Tipo", "select", [(t, t) for t in cdb.TIPOS_MANT]), Campo("titulo", "Título", requerido=True, placeholder="Cambio de aceite 10 000 km"),
          Campo("inicio", "Fecha de registro", "fecha", requerido=True), Campo("estimado", "Fecha programada / estimada", "fecha", requerido=True),
          Campo("kilometraje", "Kilometraje", "numero"), Campo("taller", "Taller"), Campo("descripcion", "Descripción", "area")]
    return cs


@r.get(BASE + "/mantenimiento")
def mantenimientos(request: Request, estado: str = "Pendiente"):
    cdb.tablas()
    cond, p = ["m.eliminado IS NULL"], {}
    if estado:
        cond.append("m.estado=:e"); p["e"] = estado
    lista = filas("SELECT m.*, v.placa, l.username operador FROM iw_car_mantenimientos m JOIN iw_car_vehiculos v ON v.id=m.vehiculo_id "
                  f"LEFT JOIN login l ON l.id=m.creado_por WHERE {' AND '.join(cond)} ORDER BY m.estimado", **p)
    for x in lista:
        x["placa_h"] = f'<a href="{BASE}/vehiculos/{x["vehiculo_id"]}">{x["placa"]}</a>'
        e, c, dias = _vigencia(x["estimado"]) if x["estado"] == "Pendiente" else (x["estado"], COLOR_ESTADO.get(x["estado"]), None)
        x["estado_h"] = _lbl(x["estado"], COLOR_ESTADO.get(x["estado"], "#8a96a3")) + (
            f' <small style="color:{c}">{("vence en " + str(dias) + " d") if dias is not None and dias >= 0 else ("vencido hace " + str(-dias) + " d") if dias is not None else ""}</small>')
    filtros = '<select class="f" name="estado" onchange="this.form.submit()">' + "".join(
        f'<option value="{v_}" {"selected" if v_ == estado else ""}>{t_}</option>' for v_, t_ in
        (("Pendiente", "Pendientes"), ("Realizado", "Realizados"), ("Cancelado", "Cancelados"), ("", "Todos"))) + "</select>"
    acc = []
    if _puede(request, "maintenance.complete"):
        acc.append({"post": BASE + "/mantenimiento/{id}/completar", "titulo": "Marcar como realizado", "icono": "fa-solid fa-check",
                    "confirma": "¿Marcar este mantenimiento como realizado hoy?"})
    if _puede(request, "maintenance.delete"):
        acc.append({"url": BASE + "/mantenimiento/{id}/eliminar", "titulo": "Eliminar con motivo", "icono": "fa-regular fa-trash-can", "modal": "sm"})
    return _pagina(request, "lista.html", antes=_tabs(request), titulo="Mantenimiento", encabezado="Mantenimiento", miga="Carros / Mantenimiento", pk="id", filas=lista,
                   columnas=[("placa_h", "Vehículo", "html"), ("tipo", "Tipo", ""), ("titulo", "Título", ""), ("estimado", "Programado", "fecha"),
                             ("realizado", "Realizado", "fecha"), ("kilometraje", "Km", "num"), ("taller", "Taller", ""), ("estado_h", "Estado", "html")],
                   url_nuevo=BASE + "/mantenimiento/nuevo" if _puede(request, "maintenance.create") else "",
                   url_editar=BASE + "/mantenimiento/{id}" if _puede(request, "maintenance.update") else "", modal_tam="md", acciones=acc, filtros=filtros)


@r.get(BASE + "/mantenimiento/nuevo")
@r.get(BASE + "/mantenimiento/{mid:int}")
def mant_form(request: Request, mid: int = 0, vehiculo: int = 0):
    cdb.tablas()
    m = fila("SELECT * FROM iw_car_mantenimientos WHERE id=:i", i=mid) if mid else {"vehiculo_id": vehiculo or "", "inicio": date.today().isoformat(),
                                                                                    "estimado": (date.today() + timedelta(days=7)).isoformat()}
    for k in ("inicio", "estimado"):
        if m and m.get(k) and not isinstance(m[k], str):
            m[k] = m[k].isoformat()
    return _pagina(request, "form.html", titulo="Editar mantenimiento" if mid else "Nuevo mantenimiento", grupos=[("", _campos_mant(not mid))], valores=m,
                   volver=BASE + "/mantenimiento", dos_col=True, ancho=["descripcion", "titulo"], boton="Guardar")


@r.post(BASE + "/mantenimiento/nuevo")
@r.post(BASE + "/mantenimiento/{mid:int}")
async def mant_guardar(request: Request, mid: int = 0):
    form = await request.form()
    try:
        d = crud.valores_form(_campos_mant(not mid), form)
        d["vehiculo_id"] = int(d.get("vehiculo_id") or 0)
        if not valor("SELECT COUNT(*) FROM iw_car_vehiculos WHERE id=:i", i=d["vehiculo_id"]):
            raise ValueError("Elige el vehículo")
        if not d.get("titulo"):
            raise ValueError("Indica el título")
        d["inicio"], d["estimado"] = _fecha(d.get("inicio"), date.today()), _fecha(d.get("estimado"))
        if not d["estimado"]:
            raise ValueError("Indica la fecha programada")
        d["kilometraje"] = int(d["kilometraje"]) if str(d.get("kilometraje") or "").strip() else None
        d["actualizado"], d["actualizado_por"] = datetime.now(), _op(request)
        if mid:
            crud.guardar("iw_car_mantenimientos", "id", mid, d)
        else:
            d["creado_por"] = _op(request)
            mid = crud.guardar("iw_car_mantenimientos", "id", 0, d)
        _audit(_op(request), f"mantenimiento #{mid} guardado")
    except ValueError as e:
        return _ir(f"{BASE}/mantenimiento/{mid or 'nuevo'}", error=str(e))
    return _ir(request.headers.get("referer", "").split("?")[0] if "/vehiculos/" in request.headers.get("referer", "") else BASE + "/mantenimiento",
               ok="Mantenimiento guardado")


@r.post(BASE + "/mantenimiento/{mid:int}/completar")
def mant_completar(request: Request, mid: int):
    with engine.begin() as c:
        c.execute(text("UPDATE iw_car_mantenimientos SET estado='Realizado', realizado=COALESCE(realizado, CURDATE()), completado=NOW(), actualizado_por=:o "
                       "WHERE id=:i AND estado='Pendiente'"), {"i": mid, "o": _op(request)})
    _audit(_op(request), f"mantenimiento #{mid} realizado")
    ref = request.headers.get("referer", "")
    return _ir(ref.split("?")[0] if "/vehiculos/" in ref else BASE + "/mantenimiento", ok="Mantenimiento marcado como realizado")


@r.get(BASE + "/mantenimiento/{mid:int}/eliminar")
def mant_eliminar_form(request: Request, mid: int):
    return _pagina(request, "form.html", titulo="Eliminar mantenimiento", grupos=[("", [Campo("motivo", "Motivo", "area", requerido=True)])], valores={},
                   volver=BASE + "/mantenimiento", boton="Eliminar", nota="Se conserva en el historial con el motivo.")


@r.post(BASE + "/mantenimiento/{mid:int}/eliminar")
async def mant_eliminar(request: Request, mid: int):
    motivo = ((await request.form()).get("motivo") or "").strip()
    if not motivo:
        return _ir(f"{BASE}/mantenimiento/{mid}/eliminar", error="Indica el motivo")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_car_mantenimientos SET eliminado=NOW(), motivo_eliminado=:m, eliminado_por=:o WHERE id=:i"),
                  {"m": motivo[:255], "o": _op(request), "i": mid})
    _audit(_op(request), f"mantenimiento #{mid} eliminado ({motivo})")
    return _ir(BASE + "/mantenimiento", ok="Mantenimiento eliminado")


# ---------------------------------------------------------------- choferes
def _campos_chofer():
    return [Campo("nombre", "Nombres y apellidos", requerido=True), Campo("dni", "DNI"), Campo("licencia", "Nº de licencia"),
            Campo("clase", "Clase / categoría", placeholder="A-I"), Campo("licencia_emision", "Emisión de licencia", "fecha"),
            Campo("licencia_vence", "Vencimiento de licencia", "fecha"), Campo("licencia_notas", "Observaciones", "area"),
            Campo("licencia_archivo", "Licencia escaneada (PDF o imagen)", "archivo", placeholder="image/*,.pdf")]


@r.get(BASE + "/choferes")
def choferes(request: Request):
    cdb.tablas()
    lista = filas("SELECT ch.*, (SELECT GROUP_CONCAT(placa SEPARATOR ', ') FROM iw_car_vehiculos v WHERE v.chofer_id=ch.id) vehiculos FROM iw_car_choferes ch ORDER BY ch.nombre")
    for x in lista:
        e, c, dias = _vigencia(x["licencia_vence"])
        x["lic_h"] = ((f'{x["licencia_vence"]:%d/%m/%Y} ' + _lbl(e, c)) if x["licencia_vence"] else "") + " " + _link_archivo(x["licencia_archivo"])
        x["estado_h"] = _lbl(x["estado"], COLOR_ESTADO.get(x["estado"], "#8a96a3"))
    acc = []
    if _puede(request, "drivers.status"):
        acc.append({"post": BASE + "/choferes/{id}/estado", "titulo": "Activar / desactivar", "icono": "fa-solid fa-power-off", "confirma": "¿Cambiar el estado del chofer?"})
    if _puede(request, "drivers.delete"):
        acc.append({"post": BASE + "/choferes/{id}/eliminar", "titulo": "Eliminar", "icono": "fa-regular fa-trash-can", "confirma": "¿Eliminar este chofer?"})
    return _pagina(request, "lista.html", antes=_tabs(request), titulo="Choferes", encabezado="Choferes", miga="Carros / Choferes", pk="id", filas=lista,
                   columnas=[("nombre", "Nombre", "link" if _puede(request, "drivers.update") else ""), ("dni", "DNI", ""), ("licencia", "Licencia", ""),
                             ("clase", "Clase", ""), ("lic_h", "Vence licencia", "html"), ("vehiculos", "Vehículos", ""), ("estado_h", "Estado", "html")],
                   url_nuevo=BASE + "/choferes/nuevo" if _puede(request, "drivers.create") else "",
                   url_editar=BASE + "/choferes/{id}" if _puede(request, "drivers.update") else "", modal_tam="md", acciones=acc)


@r.get(BASE + "/choferes/nuevo")
@r.get(BASE + "/choferes/{cid:int}")
def chofer_form(request: Request, cid: int = 0):
    cdb.tablas()
    ch = fila("SELECT * FROM iw_car_choferes WHERE id=:i", i=cid) if cid else {}
    for k in ("licencia_emision", "licencia_vence"):
        if ch and ch.get(k) and not isinstance(ch[k], str):
            ch[k] = ch[k].isoformat()
    return _pagina(request, "form.html", titulo="Editar chofer" if cid else "Nuevo chofer", grupos=[("", _campos_chofer())], valores=ch,
                   volver=BASE + "/choferes", dos_col=True, ancho=["nombre", "licencia_notas"], boton="Guardar",
                   nota=("Licencia actual: " + _link_archivo(ch["licencia_archivo"], "ver")) if cid and ch and ch.get("licencia_archivo") else "")


@r.post(BASE + "/choferes/nuevo")
@r.post(BASE + "/choferes/{cid:int}")
async def chofer_guardar(request: Request, cid: int = 0):
    form = await request.form()
    try:
        d = crud.valores_form(_campos_chofer(), form)
        d["nombre"] = " ".join((d.get("nombre") or "").split()).upper()
        if not d["nombre"]:
            raise ValueError("Indica el nombre")
        d["dni"] = (d.get("dni") or "").strip() or None
        if d["dni"] and valor("SELECT COUNT(*) FROM iw_car_choferes WHERE dni=:d AND id<>:i", d=d["dni"], i=cid):
            raise ValueError("Ese DNI ya está registrado")
        if valor("SELECT COUNT(*) FROM iw_car_choferes WHERE nombre=:n AND id<>:i", n=d["nombre"], i=cid):
            raise ValueError("Ese chofer ya está registrado")
        d["licencia_emision"], d["licencia_vence"] = _fecha(d.get("licencia_emision")), _fecha(d.get("licencia_vence"))
        a = _subir(form.get("licencia_archivo"), "drivers")
        if a:
            d["licencia_archivo"] = a
        d["actualizado"] = datetime.now()
        cid = crud.guardar("iw_car_choferes", "id", cid, d) if cid else crud.guardar("iw_car_choferes", "id", 0, d)
        _audit(_op(request), f"chofer {d['nombre']} guardado")
    except ValueError as e:
        return _ir(f"{BASE}/choferes/{cid or 'nuevo'}", error=str(e))
    return _ir(BASE + "/choferes", ok="Chofer guardado")


@r.post(BASE + "/choferes/{cid:int}/estado")
def chofer_estado(request: Request, cid: int):
    with engine.begin() as c:
        c.execute(text("UPDATE iw_car_choferes SET estado=IF(estado='Activo','Inactivo','Activo'), actualizado=NOW() WHERE id=:i"), {"i": cid})
    return _ir(BASE + "/choferes", ok="Estado del chofer actualizado")


@r.post(BASE + "/choferes/{cid:int}/eliminar")
def chofer_eliminar(request: Request, cid: int):
    if valor("SELECT COUNT(*) FROM iw_car_vehiculos WHERE chofer_id=:i", i=cid):
        return _ir(BASE + "/choferes", error="Tiene vehículos asignados: desactívalo o quita la asignación")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_car_choferes WHERE id=:i"), {"i": cid})
    _audit(_op(request), f"chofer #{cid} eliminado")
    return _ir(BASE + "/choferes", ok="Chofer eliminado")


# ---------------------------------------------------------------- caja (ingresos) y gastos
def _campos_ingreso():
    return [Campo("fecha", "Fecha", "fecha", requerido=True), Campo("monto", "Monto", "numero", prefijo="S/.", requerido=True),
            Campo("concepto", "Concepto", requerido=True), Campo("medio", "Medio de ingreso", "select",
                                                                  [(x["nombre"], x["nombre"]) for x in filas("SELECT nombre FROM iw_car_medios WHERE estado='Activo' ORDER BY nombre")]),
            Campo("operacion", "Nº de operación"), Campo("observacion", "Observación", "area")]


def _campos_gasto(general_ok: bool):
    return [Campo("vehiculo_id", "Vehículo", "select", _vehiculos_opc("— Gasto general (sin vehículo) —" if general_ok else "— Seleccionar —"),
                  requerido=not general_ok),
            Campo("fecha", "Fecha", "fecha", requerido=True), Campo("categoria_id", "Categoría", "select",
                                                                  _opciones("SELECT id, nombre FROM iw_car_categorias WHERE estado='Activo' ORDER BY nombre")),
            Campo("monto", "Monto", "numero", prefijo="S/.", requerido=True), Campo("medio", "Medio de pago", "select",
                                                                                 [(x["nombre"], x["nombre"]) for x in filas("SELECT nombre FROM iw_car_medios WHERE estado='Activo' ORDER BY nombre")]),
            Campo("comprobante", "Nº de comprobante"), Campo("descripcion", "Descripción", requerido=True), Campo("observaciones", "Observaciones", "area"),
            Campo("archivo", "Comprobante escaneado (PDF o imagen)", "archivo", placeholder="image/*,.pdf")]


def _lista_mov(request, tabla, titulo, url, desde, hasta, extra_cond="", extra_p=None, vehiculo=0, categoria=0):
    d_, h_ = _rango(desde, hasta)
    cond, p = ["x.fecha BETWEEN :d AND :h"], {"d": d_, "h": h_}
    if tabla == "iw_car_gastos":
        if vehiculo:
            cond.append("x.vehiculo_id=:v"); p["v"] = vehiculo
        if categoria:
            cond.append("x.categoria_id=:c"); p["c"] = categoria
        sql = ("SELECT x.*, v.placa, c.nombre categoria, l.username operador FROM iw_car_gastos x LEFT JOIN iw_car_vehiculos v ON v.id=x.vehiculo_id "
               "LEFT JOIN iw_car_categorias c ON c.id=x.categoria_id LEFT JOIN login l ON l.id=x.creado_por")
    else:
        sql = "SELECT x.*, l.username operador FROM iw_car_ingresos x LEFT JOIN login l ON l.id=x.creado_por"
    lista = filas(f"{sql} WHERE {' AND '.join(cond)} ORDER BY x.fecha DESC, x.id DESC LIMIT 2000", **p)
    activo = sum((Decimal(x["monto"]) for x in lista if x["estado"] == "Activo"), Decimal(0))
    anul = sum(1 for x in lista if x["estado"] != "Activo")
    for x in lista:
        x["estado_h"] = _lbl(x["estado"], COLOR_ESTADO.get(x["estado"], "#8a96a3")) + (
            f' <small title="{x.get("motivo_anulado") or ""}" style="color:#8a96a3">{(x.get("motivo_anulado") or "")[:30]}</small>' if x["estado"] != "Activo" else "")
        x["archivo_h"] = _link_archivo(x.get("archivo") or "")
        if tabla == "iw_car_gastos":
            x["placa_h"] = f'<a href="{BASE}/vehiculos/{x["vehiculo_id"]}">{x["placa"]}</a>' if x["vehiculo_id"] else '<small style="color:#8a96a3">General</small>'
    return lista, activo, anul, d_, h_


@r.get(BASE + "/caja")
def caja(request: Request, desde: str = "", hasta: str = ""):
    cdb.tablas()
    lista, activo, anul, d_, h_ = _lista_mov(request, "iw_car_ingresos", "Caja", BASE + "/caja", desde, hasta)
    saldo = (valor("SELECT COALESCE(SUM(monto),0) FROM iw_car_ingresos WHERE estado='Activo'") or 0) - \
        (valor("SELECT COALESCE(SUM(monto),0) FROM iw_car_gastos WHERE estado='Activo'") or 0)
    acc = [{"url": BASE + "/caja/{id}/anular", "titulo": "Anular", "icono": "fa-solid fa-ban", "modal": "sm"}] if _puede(request, "income.void") else []
    return _pagina(request, "lista.html", antes=_tabs(request), titulo="Caja · Ingresos", encabezado="Caja", miga="Carros / Caja", pk="id", filas=lista,
                   columnas=[("id", "Nº", ""), ("fecha", "Fecha", "fecha"), ("concepto", "Concepto", ""), ("medio", "Medio", ""), ("operacion", "Operación", ""),
                             ("monto", "Monto", "soles"), ("operador", "Registró", ""), ("estado_h", "Estado", "html")],
                   url_nuevo=BASE + "/caja/nuevo" if _puede(request, "income.create") else "",
                   url_editar=BASE + "/caja/{id}" if _puede(request, "income.update") else "", modal_tam="md", acciones=acc,
                   barra=_barra_fechas(BASE + "/caja", d_, h_),
                   tarjetas=[{"titulo": "Ingresos del periodo", "valor": f"S/ {activo:,.2f}", "clase": "bg-teal", "icono": "fa-solid fa-arrow-down"},
                             {"titulo": "Anulados", "valor": anul, "clase": "bg-oscuro", "icono": "fa-solid fa-ban"},
                             {"titulo": "Saldo disponible (todo)", "valor": f"S/ {Decimal(saldo):,.2f}", "clase": "bg-azul", "icono": "fa-solid fa-wallet"}])


@r.get(BASE + "/caja/nuevo")
@r.get(BASE + "/caja/{iid:int}")
def ingreso_form(request: Request, iid: int = 0):
    cdb.tablas()
    x = fila("SELECT * FROM iw_car_ingresos WHERE id=:i", i=iid) if iid else {"fecha": date.today().isoformat()}
    if x and x.get("fecha") and not isinstance(x["fecha"], str):
        x["fecha"] = x["fecha"].isoformat()
    if iid and x and x["estado"] != "Activo":
        return _ir(BASE + "/caja", error="Un ingreso anulado no se puede editar")
    return _pagina(request, "form.html", titulo="Editar ingreso" if iid else "Nuevo ingreso", grupos=[("", _campos_ingreso())], valores=x,
                   volver=BASE + "/caja", dos_col=True, ancho=["concepto", "observacion"], boton="Guardar")


@r.post(BASE + "/caja/nuevo")
@r.post(BASE + "/caja/{iid:int}")
async def ingreso_guardar(request: Request, iid: int = 0):
    form = await request.form()
    try:
        d = crud.valores_form(_campos_ingreso(), form)
        d["monto"] = _dec(d.get("monto"))
        if d["monto"] <= 0:
            raise ValueError("El monto debe ser mayor que cero")
        if not d.get("concepto"):
            raise ValueError("Indica el concepto")
        d["fecha"] = _fecha(d.get("fecha"), date.today())
        d["actualizado"] = datetime.now()
        if iid:
            crud.guardar("iw_car_ingresos", "id", iid, d)
        else:
            d["creado_por"] = _op(request)
            iid = crud.guardar("iw_car_ingresos", "id", 0, d)
        _audit(_op(request), f"ingreso #{iid} S/ {d['monto']} guardado")
    except ValueError as e:
        return _ir(f"{BASE}/caja/{iid or 'nuevo'}", error=str(e))
    return _ir(BASE + "/caja", ok="Ingreso guardado")


def _anular_form(request, url, titulo):
    return _pagina(request, "form.html", titulo=titulo, grupos=[("", [Campo("motivo", "Motivo de la anulación", "area", requerido=True)])], valores={},
                   volver=url, boton="Anular", nota="El registro se conserva para auditoría y deja de sumar en los totales.")


async def _anular(request, tabla, xid, url, que):
    motivo = ((await request.form()).get("motivo") or "").strip()
    if not motivo:
        return _ir(url, error="Indica el motivo")
    with engine.begin() as c:
        n = c.execute(text(f"UPDATE {tabla} SET estado='Anulado', motivo_anulado=:m, anulado_por=:o, anulado=NOW() WHERE id=:i AND estado='Activo'"),
                      {"m": motivo[:255], "o": _op(request), "i": xid}).rowcount
    if n:
        _audit(_op(request), f"{que} #{xid} anulado ({motivo})")
    return _ir(url, ok=f"{que.capitalize()} anulado")


@r.get(BASE + "/caja/{iid:int}/anular")
def ingreso_anular_form(request: Request, iid: int):
    return _anular_form(request, BASE + "/caja", f"Anular ingreso Nº {iid}")


@r.post(BASE + "/caja/{iid:int}/anular")
async def ingreso_anular(request: Request, iid: int):
    return await _anular(request, "iw_car_ingresos", iid, BASE + "/caja", "ingreso")


@r.get(BASE + "/gastos")
def gastos(request: Request, desde: str = "", hasta: str = "", vehiculo: int = 0, categoria: int = 0):
    cdb.tablas()
    lista, activo, anul, d_, h_ = _lista_mov(request, "iw_car_gastos", "Gastos", BASE + "/gastos", desde, hasta, vehiculo=vehiculo, categoria=categoria)
    acc = [{"url": BASE + "/gastos/{id}/anular", "titulo": "Anular", "icono": "fa-solid fa-ban", "modal": "sm"}] if _puede(request, "expenses.void") else []
    vs = "".join(f'<option value="{v_}" {"selected" if str(vehiculo) == v_ else ""}>{t_}</option>' for v_, t_ in _vehiculos_opc("Todos los vehículos"))
    cs = "".join(f'<option value="{v_}" {"selected" if str(categoria) == v_ else ""}>{t_}</option>' for v_, t_ in
                 _opciones("SELECT id, nombre FROM iw_car_categorias ORDER BY nombre", "Todas las categorías"))
    filtros = (f'<input type="hidden" name="desde" value="{d_}"><input type="hidden" name="hasta" value="{h_}">'
               f'<select class="f" name="vehiculo" onchange="this.form.submit()">{vs}</select><select class="f" name="categoria" onchange="this.form.submit()">{cs}</select>')
    return _pagina(request, "lista.html", antes=_tabs(request), titulo="Gastos", encabezado="Gastos", miga="Carros / Gastos", pk="id", filas=lista,
                   columnas=[("id", "Nº", ""), ("fecha", "Fecha", "fecha"), ("placa_h", "Vehículo", "html"), ("categoria", "Categoría", ""),
                             ("descripcion", "Descripción", ""), ("medio", "Medio", ""), ("comprobante", "Comprobante", ""), ("archivo_h", "", "html"),
                             ("monto", "Monto", "soles"), ("operador", "Registró", ""), ("estado_h", "Estado", "html")],
                   url_nuevo=BASE + "/gastos/nuevo" + (f"?vehiculo={vehiculo}" if vehiculo else "") if _puede(request, "expenses.create") else "",
                   url_editar=BASE + "/gastos/{id}" if _puede(request, "expenses.update") else "", modal_tam="md", acciones=acc,
                   barra=_barra_fechas(BASE + "/gastos", d_, h_, f'<input type="hidden" name="vehiculo" value="{vehiculo}"><input type="hidden" name="categoria" value="{categoria}">'),
                   filtros=filtros,
                   tarjetas=[{"titulo": "Gastos del periodo", "valor": f"S/ {activo:,.2f}", "clase": "bg-indigo", "icono": "fa-solid fa-arrow-up"},
                             {"titulo": "Registros", "valor": len(lista) - anul, "clase": "bg-azul", "icono": "fa-solid fa-receipt"},
                             {"titulo": "Anulados", "valor": anul, "clase": "bg-oscuro", "icono": "fa-solid fa-ban"}])


@r.get(BASE + "/gastos/nuevo")
@r.get(BASE + "/gastos/{gid:int}")
def gasto_form(request: Request, gid: int = 0, vehiculo: int = 0):
    cdb.tablas()
    x = fila("SELECT * FROM iw_car_gastos WHERE id=:i", i=gid) if gid else {"fecha": date.today().isoformat(), "vehiculo_id": vehiculo or ""}
    if x and x.get("fecha") and not isinstance(x["fecha"], str):
        x["fecha"] = x["fecha"].isoformat()
    if gid and x and x["estado"] != "Activo":
        return _ir(BASE + "/gastos", error="Un gasto anulado no se puede editar")
    return _pagina(request, "form.html", titulo="Editar gasto" if gid else "Nuevo gasto", grupos=[("", _campos_gasto(cdb.ajuste("gasto_general") == "1"))],
                   valores=x, volver=BASE + "/gastos", dos_col=True, ancho=["descripcion", "observaciones"], boton="Guardar",
                   nota=("Comprobante actual: " + _link_archivo(x["archivo"], "ver")) if gid and x and x.get("archivo") else "")


@r.post(BASE + "/gastos/nuevo")
@r.post(BASE + "/gastos/{gid:int}")
async def gasto_guardar(request: Request, gid: int = 0):
    form = await request.form()
    general = cdb.ajuste("gasto_general") == "1"
    try:
        d = crud.valores_form(_campos_gasto(general), form)
        d["vehiculo_id"] = int(d["vehiculo_id"]) if d.get("vehiculo_id") else None
        if not d["vehiculo_id"] and not general:
            raise ValueError("Elige el vehículo (los gastos generales están desactivados en Carros › Ajustes)")
        d["categoria_id"] = int(d.get("categoria_id") or 0)
        if not valor("SELECT COUNT(*) FROM iw_car_categorias WHERE id=:i", i=d["categoria_id"]):
            raise ValueError("Elige la categoría")
        d["monto"] = _dec(d.get("monto"))
        if d["monto"] <= 0:
            raise ValueError("El monto debe ser mayor que cero")
        if not d.get("descripcion"):
            raise ValueError("Indica la descripción")
        d["fecha"] = _fecha(d.get("fecha"), date.today())
        a = _subir(form.get("archivo"), "expenses")
        if a:
            d["archivo"] = a
        d["actualizado"] = datetime.now()
        if gid:
            crud.guardar("iw_car_gastos", "id", gid, d)
        else:
            d["creado_por"] = _op(request)
            gid = crud.guardar("iw_car_gastos", "id", 0, d)
        _audit(_op(request), f"gasto #{gid} S/ {d['monto']} guardado")
    except ValueError as e:
        return _ir(f"{BASE}/gastos/{gid or 'nuevo'}", error=str(e))
    ref = request.headers.get("referer", "")
    return _ir(f"{BASE}/vehiculos/{d['vehiculo_id']}" if "/vehiculos/" in ref and d.get("vehiculo_id") else BASE + "/gastos", ok="Gasto guardado")


@r.get(BASE + "/gastos/{gid:int}/anular")
def gasto_anular_form(request: Request, gid: int):
    return _anular_form(request, BASE + "/gastos", f"Anular gasto Nº {gid}")


@r.post(BASE + "/gastos/{gid:int}/anular")
async def gasto_anular(request: Request, gid: int):
    return await _anular(request, "iw_car_gastos", gid, BASE + "/gastos", "gasto")


# ---------------------------------------------------------------- reportes
def _datos_reporte(desde, hasta, vehiculo):
    d_, h_ = _rango(desde, hasta)
    cv, p = ("AND g.vehiculo_id=:v", {"v": vehiculo}) if vehiculo else ("", {})
    ing = Decimal(valor("SELECT COALESCE(SUM(monto),0) FROM iw_car_ingresos WHERE estado='Activo' AND fecha BETWEEN :d AND :h", d=d_, h=h_) or 0)
    gas = Decimal(valor(f"SELECT COALESCE(SUM(g.monto),0) FROM iw_car_gastos g WHERE g.estado='Activo' AND g.fecha BETWEEN :d AND :h {cv}", d=d_, h=h_, **p) or 0)
    por_cat = filas(f"SELECT c.nombre, COUNT(*) n, SUM(g.monto) t FROM iw_car_gastos g JOIN iw_car_categorias c ON c.id=g.categoria_id WHERE g.estado='Activo' "
                    f"AND g.fecha BETWEEN :d AND :h {cv} GROUP BY c.nombre ORDER BY t DESC", d=d_, h=h_, **p)
    por_veh = filas(f"SELECT COALESCE(v.placa,'General') placa, v.id, COUNT(*) n, SUM(g.monto) t FROM iw_car_gastos g LEFT JOIN iw_car_vehiculos v ON v.id=g.vehiculo_id "
                    f"WHERE g.estado='Activo' AND g.fecha BETWEEN :d AND :h {cv} GROUP BY v.placa, v.id ORDER BY t DESC", d=d_, h=h_, **p)
    por_mes = filas(f"SELECT DATE_FORMAT(g.fecha,'%Y-%m') mes, SUM(g.monto) t FROM iw_car_gastos g WHERE g.estado='Activo' AND g.fecha BETWEEN :d AND :h {cv} "
                    f"GROUP BY mes ORDER BY mes", d=d_, h=h_, **p)
    detalle = filas(f"SELECT g.id, g.fecha, COALESCE(v.placa,'General') placa, c.nombre categoria, g.descripcion, g.medio, g.comprobante, g.monto FROM iw_car_gastos g "
                    f"LEFT JOIN iw_car_vehiculos v ON v.id=g.vehiculo_id LEFT JOIN iw_car_categorias c ON c.id=g.categoria_id WHERE g.estado='Activo' "
                    f"AND g.fecha BETWEEN :d AND :h {cv} ORDER BY g.fecha, g.id", d=d_, h=h_, **p)
    return d_, h_, ing, gas, por_cat, por_veh, por_mes, detalle


@r.get(BASE + "/reportes")
def reportes(request: Request, desde: str = "", hasta: str = "", vehiculo: int = 0):
    cdb.tablas()
    d_, h_, ing, gas, por_cat, por_veh, por_mes, detalle = _datos_reporte(desde, hasta, vehiculo)
    return _pagina(request, "carros_reportes.html", tabs=_tabs(request), desde=d_, hasta=h_, vehiculo=vehiculo, ing=ing, gas=gas, por_cat=por_cat, por_veh=por_veh,
                   por_mes=por_mes, detalle=detalle, vehiculos=_vehiculos_opc("Todos los vehículos"), base=BASE, puede=lambda p: _puede(request, p),
                   csv=BASE + "/reportes.csv?" + urlencode({"desde": d_, "hasta": h_, "vehiculo": vehiculo}))


@r.get(BASE + "/reportes.csv")
def reportes_csv(request: Request, desde: str = "", hasta: str = "", vehiculo: int = 0):
    d_, h_, ing, gas, por_cat, por_veh, _, detalle = _datos_reporte(desde, hasta, vehiculo)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Reporte de gastos", f"{d_:%d/%m/%Y} al {h_:%d/%m/%Y}"])
    w.writerow(["Ingresos", f"{ing:.2f}"]); w.writerow(["Gastos", f"{gas:.2f}"]); w.writerow(["Saldo", f"{ing - gas:.2f}"]); w.writerow([])
    w.writerow(["Nº", "Fecha", "Vehículo", "Categoría", "Descripción", "Medio", "Comprobante", "Monto"])
    for x in detalle:
        w.writerow([x["id"], f"{x['fecha']:%d/%m/%Y}", x["placa"], x["categoria"], x["descripcion"], x["medio"], x["comprobante"], f"{x['monto']:.2f}"])
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="carros_gastos_{d_}_{h_}.csv"'})


# ---------------------------------------------------------------- indicadores KPI
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]


def _datos_kpi(mes: str, desde: str, hasta: str):
    hoy = date.today()
    try:
        m0 = date(int(mes[:4]), int(mes[5:7]), 1)
    except (ValueError, IndexError):
        m0 = hoy.replace(day=1)
    rango = False
    d_, h_ = m0, (m0.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    if desde and hasta:
        try:
            a, b = date.fromisoformat(desde), date.fromisoformat(hasta)
            if a <= b:
                d_, h_, rango = a, b, True
        except ValueError:
            pass
    av = _aviso_dias()
    v = lambda sql, **p: valor(sql, **p) or 0  # noqa: E731
    total = int(v("SELECT COUNT(*) FROM iw_car_vehiculos"))
    ult = "id IN (SELECT MAX(id) FROM iw_car_documentos WHERE tipo=:t GROUP BY vehiculo_id)"
    ing_h = Decimal(v("SELECT COALESCE(SUM(monto),0) FROM iw_car_ingresos WHERE estado='Activo' AND fecha=:f", f=hoy))
    gas_h = Decimal(v("SELECT COALESCE(SUM(monto),0) FROM iw_car_gastos WHERE estado='Activo' AND fecha=:f", f=hoy))
    ing = Decimal(v("SELECT COALESCE(SUM(monto),0) FROM iw_car_ingresos WHERE estado='Activo' AND fecha BETWEEN :d AND :h", d=d_, h=h_))
    gas = Decimal(v("SELECT COALESCE(SUM(monto),0) FROM iw_car_gastos WHERE estado='Activo' AND fecha BETWEEN :d AND :h", d=d_, h=h_))
    s_ = lambda x: f"S/ {x:,.2f}"  # noqa: E731
    tarjetas = [
        ("Vehículos totales", total, "fa-car"), ("Activos", int(v("SELECT COUNT(*) FROM iw_car_vehiculos WHERE estado='Activo'")), "fa-circle-check"),
        ("Inactivos", int(v("SELECT COUNT(*) FROM iw_car_vehiculos WHERE estado='Inactivo'")), "fa-circle-xmark"),
        ("Taller / mantenimiento", int(v("SELECT COUNT(*) FROM iw_car_vehiculos WHERE estado IN ('En taller','En mantenimiento')")), "fa-screwdriver-wrench"),
        ("SOAT vencidos", int(v(f"SELECT COUNT(*) FROM iw_car_documentos WHERE tipo=:t AND {ult} AND vence < CURDATE()", t="SOAT")), "fa-shield-halved"),
        ("Revisiones vencidas", int(v(f"SELECT COUNT(*) FROM iw_car_documentos WHERE tipo=:t AND {ult} AND vence < CURDATE()", t="REVISION")), "fa-clipboard-check"),
        ("Brevetes por vencer", int(v("SELECT COUNT(*) FROM iw_car_choferes WHERE licencia_vence BETWEEN CURDATE() AND :l", l=hoy + timedelta(days=av))), "fa-id-card"),
        ("Mantenimientos pendientes", int(v("SELECT COUNT(*) FROM iw_car_mantenimientos WHERE eliminado IS NULL AND estado='Pendiente'")), "fa-list-check"),
        ("Mantenimientos vencidos", int(v("SELECT COUNT(*) FROM iw_car_mantenimientos WHERE eliminado IS NULL AND estado='Pendiente' AND estimado < CURDATE()")), "fa-triangle-exclamation"),
        ("Realizados en el periodo", int(v("SELECT COUNT(*) FROM iw_car_mantenimientos WHERE eliminado IS NULL AND estado='Realizado' AND realizado BETWEEN :d AND :h",
                                           d=d_, h=h_)), "fa-circle-check"),
        ("Ingresos hoy", s_(ing_h), "fa-calendar-day"), ("Gastos hoy", s_(gas_h), "fa-calendar-day"), ("Saldo hoy", s_(ing_h - gas_h), "fa-wallet"),
        ("Ingresos del periodo", s_(ing), "fa-arrow-trend-up"), ("Gastos del periodo", s_(gas), "fa-arrow-trend-down"),
        ("Saldo neto del periodo", s_(ing - gas), "fa-wallet"), ("Costo promedio / vehículo", s_(gas / total if total else Decimal(0)), "fa-calculator")]
    por_mes = [{"label": f"{MESES[int(x['mes'][5:7])]} {x['mes'][:4]}", "total": x["t"]} for x in filas(
        "SELECT DATE_FORMAT(fecha,'%Y-%m') mes, ROUND(SUM(monto),2) t FROM iw_car_gastos WHERE estado='Activo' AND fecha BETWEEN :d AND :h GROUP BY mes ORDER BY mes",
        d=d_, h=h_)]
    por_veh = filas("SELECT COALESCE(v.placa,'General') label, ROUND(SUM(g.monto),2) total FROM iw_car_gastos g LEFT JOIN iw_car_vehiculos v ON v.id=g.vehiculo_id "
                    "WHERE g.estado='Activo' AND g.fecha BETWEEN :d AND :h GROUP BY label ORDER BY total DESC LIMIT 8", d=d_, h=h_)
    por_cat = filas("SELECT c.nombre label, ROUND(SUM(g.monto),2) total FROM iw_car_gastos g JOIN iw_car_categorias c ON c.id=g.categoria_id "
                    "WHERE g.estado='Activo' AND g.fecha BETWEEN :d AND :h GROUP BY c.id, c.nombre ORDER BY total DESC LIMIT 8", d=d_, h=h_)
    ant = (m0 - timedelta(days=1)).replace(day=1)
    sig = (m0.replace(day=28) + timedelta(days=4)).replace(day=1)
    return {"d": d_, "h": h_, "rango": rango, "mes": m0, "mes_txt": f"{MESES[m0.month]} {m0.year}", "ant": ant.strftime("%Y-%m"), "sig": sig.strftime("%Y-%m"),
            "actual": hoy.strftime("%Y-%m"), "es_actual": not rango and m0 == hoy.replace(day=1), "tarjetas": tarjetas, "por_mes": por_mes, "por_veh": por_veh,
            "por_cat": por_cat}


@r.get(BASE + "/kpi")
def kpi(request: Request, mes: str = "", desde: str = "", hasta: str = ""):
    cdb.tablas()
    k = _datos_kpi(mes, desde, hasta)
    return _pagina(request, "carros_kpi.html", tabs=_tabs(request), k=k, base=BASE, exportar=_puede(request, "kpi.export"),
                   csv=BASE + "/kpi.csv?" + urlencode({"mes": k["mes"].strftime("%Y-%m"), **({"desde": k["d"], "hasta": k["h"]} if k["rango"] else {})}))


@r.get(BASE + "/kpi.csv")
def kpi_csv(request: Request, mes: str = "", desde: str = "", hasta: str = ""):
    k = _datos_kpi(mes, desde, hasta)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Indicadores KPI", f"{k['d']:%d/%m/%Y} al {k['h']:%d/%m/%Y}"]); w.writerow([])
    for t, val, _ in k["tarjetas"]:
        w.writerow([t, str(val).replace("S/ ", "").replace(",", "")])
    for titulo, lista in (("Gastos por mes", k["por_mes"]), ("Vehículos con mayor gasto", k["por_veh"]), ("Distribución por categoría", k["por_cat"])):
        w.writerow([]); w.writerow([titulo])
        for x in lista:
            w.writerow([x["label"], f"{x['total']:.2f}"])
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="carros_kpi_{k["d"]}_{k["h"]}.csv"'})


# ---------------------------------------------------------------- catálogos y ajustes
@r.get(BASE + "/catalogos")
def catalogos(request: Request):
    cdb.tablas()
    cats = filas("SELECT c.*, (SELECT COUNT(*) FROM iw_car_gastos g WHERE g.categoria_id=c.id) usos FROM iw_car_categorias c ORDER BY c.nombre")
    meds = filas("SELECT * FROM iw_car_medios ORDER BY nombre")
    return _pagina(request, "carros_catalogos.html", tabs=_tabs(request), cats=cats, meds=meds, base=BASE, aviso=_aviso_dias(), general=cdb.ajuste("gasto_general") == "1",
                   puede=lambda p: _puede(request, p))


@r.post(BASE + "/catalogos/{tipo}/nuevo")
async def catalogo_nuevo(request: Request, tipo: str):
    tabla = {"categorias": "iw_car_categorias", "medios": "iw_car_medios"}.get(tipo)
    nombre = " ".join(((await request.form()).get("nombre") or "").split())[:80]
    if not tabla or not nombre:
        return _ir(BASE + "/catalogos", error="Escribe el nombre")
    if valor(f"SELECT COUNT(*) FROM {tabla} WHERE nombre=:n", n=nombre):
        return _ir(BASE + "/catalogos", error=f"«{nombre}» ya existe")
    with engine.begin() as c:
        c.execute(text(f"INSERT INTO {tabla} (nombre) VALUES (:n)"), {"n": nombre})
    return _ir(BASE + "/catalogos", ok=f"«{nombre}» agregado")


@r.post(BASE + "/catalogos/{tipo}/{cid:int}/estado")
def catalogo_estado(request: Request, tipo: str, cid: int):
    tabla = {"categorias": "iw_car_categorias", "medios": "iw_car_medios"}.get(tipo)
    if tabla:
        with engine.begin() as c:
            c.execute(text(f"UPDATE {tabla} SET estado=IF(estado='Activo','Inactivo','Activo') WHERE id=:i"), {"i": cid})
    return _ir(BASE + "/catalogos", ok="Estado actualizado")


@r.post(BASE + "/ajustes")
async def ajustes_guardar(request: Request):
    form = await request.form()
    try:
        dias = int(form.get("aviso_dias") or 30)
        if not 1 <= dias <= 365:
            raise ValueError
    except ValueError:
        return _ir(BASE + "/catalogos", error="Los días de aviso deben estar entre 1 y 365")
    cdb.guardar_ajuste("aviso_dias", str(dias))
    cdb.guardar_ajuste("gasto_general", "1" if form.get("gasto_general") else "0")
    _audit(_op(request), f"ajustes: aviso {dias} días, gastos generales {'sí' if form.get('gasto_general') else 'no'}")
    return _ir(BASE + "/catalogos", ok="Ajustes guardados")


# ---------------------------------------------------------------- archivos
@r.get(BASE + "/archivo/{ruta:path}")
def archivo(ruta: str):
    base = os.path.realpath(cdb.ARCHIVOS)
    p = os.path.realpath(os.path.join(base, ruta))
    if not p.startswith(base + os.sep) or not os.path.isfile(p):
        return HTMLResponse("Archivo no encontrado", status_code=404)
    return FileResponse(p)
