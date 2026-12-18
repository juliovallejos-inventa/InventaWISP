"""Almacén › Catálogo (con fotos desde el celular) y Almacenes (multi-almacén) — Julio 17/12/2026.

Primer paso del módulo de Almacén/Kardex: el catálogo de productos y la lista de almacenes. Los movimientos (ingresos,
salidas, transferencias, Kardex) vienen después y usan estas tablas.

- Catálogo: la misma tabla `productos` de MikroWISP (tipo producto/accesorio) ampliada con `iw_alm_productos`
  (categoría, tipo de control serie/cantidad/metros, unidad, código, marca, modelo, stock mínimo, activo).
- Fotos: se toman con la cámara del celular; el navegador las achica antes de subir y el servidor las deja en JPEG sin
  metadatos (fotos.optimizar) + miniatura de 400 px para las listas. Carpeta /archivos/almacen/productos/<id>/.
- Almacenes: cuantos se necesiten (principal, zona/POP, móvil de técnico, cuadrilla), con responsable y ubicaciones.
"""
import io
import os
import uuid
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy import text

from .db import engine, fila, filas, valor

r = APIRouter()
CARPETA = "/archivos/almacen/productos"
CONTROLES = [("serie", "Por serie / MAC (ONU, router…)"), ("cantidad", "Por cantidad (conectores, cajas…)"), ("metros", "Por metros (cable)")]
CONTROL_TXT = {"serie": "Serie", "cantidad": "Cantidad", "metros": "Metros"}
UNIDADES = ["unidades", "metros", "rollos", "cajas", "kg", "litros", "pares", "juegos"]
CATEGORIAS = ["Equipos (ONU / Router)", "Cables", "Conectores y empalmes", "Cajas y splitters", "Herrajes y ferretería",
              "Herramientas", "Equipos de medición", "EPP y uniformes", "Otros"]
TIPOS_ALM = [("principal", "Principal"), ("zona", "Zona / POP"), ("movil", "Móvil de técnico"), ("cuadrilla", "Cuadrilla")]
TIPO_ALM_TXT = dict(TIPOS_ALM)
MAX_FOTOS = 8


def tablas():
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_productos (producto_id INT PRIMARY KEY, categoria VARCHAR(60) NOT NULL DEFAULT '', "
            "control VARCHAR(10) NOT NULL DEFAULT 'cantidad', unidad VARCHAR(20) NOT NULL DEFAULT 'unidades', codigo VARCHAR(60) NOT NULL DEFAULT '', "
            "marca VARCHAR(80) NOT NULL DEFAULT '', modelo VARCHAR(80) NOT NULL DEFAULT '', stock_min DECIMAL(12,2) NOT NULL DEFAULT 0, "
            "activo TINYINT NOT NULL DEFAULT 1, creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "actualizado DATETIME NULL) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_fotos (id INT AUTO_INCREMENT PRIMARY KEY, producto_id INT NOT NULL, archivo VARCHAR(120) NOT NULL, "
            "principal TINYINT NOT NULL DEFAULT 0, subido_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "KEY k_p (producto_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_almacenes (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(100) NOT NULL, tipo VARCHAR(12) NOT NULL DEFAULT 'principal', "
            "responsable_id INT NOT NULL DEFAULT 0, direccion VARCHAR(255) NOT NULL DEFAULT '', notas TEXT, activo TINYINT NOT NULL DEFAULT 1, "
            "creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_ubicaciones (id INT AUTO_INCREMENT PRIMARY KEY, almacen_id INT NOT NULL, nombre VARCHAR(80) NOT NULL, "
            "orden INT NOT NULL DEFAULT 0, KEY k_a (almacen_id)) DEFAULT CHARSET=utf8mb4"))


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


def _op(request) -> int:
    return int((getattr(request.state, "op", None) or {}).get("id") or 0)


def _num(v, d=0.0) -> float:
    try:
        return float(str(v).replace(",", ".").strip() or d)
    except ValueError:
        return d


def _txt(v, n=255) -> str:
    return " ".join(str(v or "").split())[:n]


# ================================================================ CATÁLOGO
def _stock() -> dict[int, float]:
    """Stock disponible de hoy (tabla almacen de MikroWISP) hasta que entre el Kardex."""
    return {int(x["productoid"]): float(x["n"] or 0) for x in filas(
        "SELECT a.productoid, CASE WHEN MAX(p.tipo)='accesorio' THEN SUM(a.cantidad) ELSE COUNT(*) END n FROM almacen a "
        "JOIN productos p ON p.id=a.productoid WHERE a.estado='disponible' GROUP BY a.productoid")}


def _fotos(pids) -> dict[int, list]:
    ids = [int(i) for i in pids if i]
    if not ids:
        return {}
    res: dict[int, list] = {}
    for f in filas(f"SELECT * FROM iw_alm_fotos WHERE producto_id IN ({','.join(map(str, ids))}) ORDER BY principal DESC, id"):
        res.setdefault(int(f["producto_id"]), []).append(dict(f))
    return res


@r.get("/almacen/catalogo")
def catalogo(request: Request, cat: str = "", ver: str = "activos"):
    tablas()
    lista = [dict(x) for x in filas(
        "SELECT p.id, p.producto, p.tipo, p.medida, p.costo, e.categoria, e.control, e.unidad, e.codigo, e.marca, e.modelo, e.stock_min, "
        "COALESCE(e.activo,1) activo FROM productos p LEFT JOIN iw_alm_productos e ON e.producto_id=p.id "
        "WHERE p.tipo IN ('producto','accesorio') ORDER BY p.producto")]
    st, fts = _stock(), _fotos([x["id"] for x in lista])
    cats = sorted({x["categoria"] for x in lista if x["categoria"]} | set(CATEGORIAS), key=lambda c: (c == "Otros", c))
    for x in lista:
        x["control"] = x["control"] or ("serie" if x["tipo"] == "producto" else "cantidad")
        x["unidad"] = x["unidad"] or x["medida"] or "unidades"
        x["stock"] = st.get(int(x["id"]), 0)
        x["bajo"] = float(x["stock_min"] or 0) > 0 and x["stock"] < float(x["stock_min"] or 0)
        x["foto"] = (fts.get(int(x["id"])) or [None])[0]
        x["nfotos"] = len(fts.get(int(x["id"])) or [])
    if ver != "todos":
        lista = [x for x in lista if x["activo"]]
    if cat:
        lista = [x for x in lista if (x["categoria"] or "Sin categoría") == cat]
    return _pagina(request, "alm_catalogo.html", titulo="Catálogo de productos", lista=lista, cats=cats, cat=cat, ver=ver,
                   control_txt=CONTROL_TXT)


@r.get("/almacen/catalogo/nuevo")
@r.get("/almacen/catalogo/{pid:int}")
def producto_ver(request: Request, pid: int = 0):
    tablas()
    v = {"control": "cantidad", "unidad": "unidades", "activo": 1, "stock_min": 0, "impuesto": 0, "costo": 0, "categoria": ""}
    if pid:
        p = fila("SELECT p.*, e.categoria, e.control, e.unidad, e.codigo, e.marca, e.modelo, e.stock_min, COALESCE(e.activo,1) activo "
                 "FROM productos p LEFT JOIN iw_alm_productos e ON e.producto_id=p.id WHERE p.id=:i AND p.tipo IN ('producto','accesorio')", i=pid)
        if not p:
            return _ir("/almacen/catalogo", error="Ese producto no existe")
        v = dict(p)
        v["control"] = v["control"] or ("serie" if v["tipo"] == "producto" else "cantidad")
        v["unidad"] = v["unidad"] or v["medida"] or "unidades"
    usados = [x["categoria"] for x in filas("SELECT DISTINCT categoria FROM iw_alm_productos WHERE categoria<>''")]
    return _pagina(request, "alm_producto.html", titulo=("Editar producto" if pid else "Nuevo producto"), v=v, pid=pid,
                   fotos=_fotos([pid]).get(pid, []) if pid else [], controles=CONTROLES, unidades=UNIDADES,
                   categorias=sorted(set(CATEGORIAS) | set(usados)), stock=_stock().get(pid, 0) if pid else 0, max_fotos=MAX_FOTOS)


async def _guardar_fotos(pid: int, archivos, op: int) -> int:
    from .fotos import optimizar
    from PIL import Image
    ya = int(valor("SELECT COUNT(*) FROM iw_alm_fotos WHERE producto_id=:p", p=pid) or 0)
    carpeta = os.path.join(CARPETA, str(pid))
    os.makedirs(carpeta, exist_ok=True)
    n = 0
    for up in archivos:
        if ya + n >= MAX_FOTOS:
            break
        datos = await up.read()
        if not datos or len(datos) > 20 * 1024 * 1024:
            continue
        jpg, _w, _h = optimizar(datos)
        base = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"
        with open(os.path.join(carpeta, base + ".jpg"), "wb") as fh:
            fh.write(jpg)
        im = Image.open(io.BytesIO(jpg))
        im.thumbnail((400, 400))
        im.save(os.path.join(carpeta, base + "_t.jpg"), "JPEG", quality=78, optimize=True)
        with engine.begin() as c:
            c.execute(text("INSERT INTO iw_alm_fotos (producto_id, archivo, principal, subido_por) VALUES (:p,:a,:pr,:o)"),
                      {"p": pid, "a": base + ".jpg", "pr": 1 if ya + n == 0 else 0, "o": op})
        n += 1
    return n


@r.post("/almacen/catalogo/nuevo")
@r.post("/almacen/catalogo/{pid:int}")
async def producto_guardar(request: Request, pid: int = 0):
    tablas()
    f = await request.form()
    nombre = _txt(f.get("producto"), 150)
    if not nombre:
        return _ir(f"/almacen/catalogo/{pid or 'nuevo'}", error="Escribe el nombre del producto")
    control = str(f.get("control") or "cantidad")
    control = control if control in CONTROL_TXT else "cantidad"
    unidad = "metros" if control == "metros" else ("unidades" if control == "serie" else (_txt(f.get("unidad"), 20) or "unidades"))
    tipo = "producto" if control == "serie" else "accesorio"
    if pid and tipo != valor("SELECT tipo FROM productos WHERE id=:i", i=pid) and valor("SELECT COUNT(*) FROM almacen WHERE productoid=:i", i=pid):
        return _ir(f"/almacen/catalogo/{pid}", error="No se puede cambiar el tipo de control: ya hay stock registrado de este producto")
    base = {"producto": nombre, "medida": unidad, "tipo": tipo, "costo": round(_num(f.get("costo")), 2),
            "impuesto": round(_num(f.get("impuesto")), 2), "descripcion": str(f.get("descripcion") or "").strip()[:2000]}
    ext = {"categoria": _txt(f.get("categoria"), 60), "control": control, "unidad": unidad, "codigo": _txt(f.get("codigo"), 60),
           "marca": _txt(f.get("marca"), 80), "modelo": _txt(f.get("modelo"), 80), "stock_min": max(0.0, _num(f.get("stock_min"))),
           "activo": 1 if f.get("activo") else 0}
    if ext["codigo"] and valor("SELECT producto_id FROM iw_alm_productos WHERE codigo=:c AND producto_id<>:p", c=ext["codigo"], p=pid):
        return _ir(f"/almacen/catalogo/{pid or 'nuevo'}", error=f"El código {ext['codigo']} ya lo tiene otro producto")
    with engine.begin() as c:
        if pid:
            c.execute(text("UPDATE productos SET producto=:producto, medida=:medida, tipo=:tipo, costo=:costo, impuesto=:impuesto, "
                           "descripcion=:descripcion WHERE id=:id"), {**base, "id": pid})
        else:
            pid = int(c.execute(text("INSERT INTO productos (producto, descripcion, costo, medida, tipo, impuesto, clave_invoice) "
                                     "VALUES (:producto,:descripcion,:costo,:medida,:tipo,:impuesto,'')"), base).lastrowid)
        c.execute(text("INSERT INTO iw_alm_productos (producto_id, categoria, control, unidad, codigo, marca, modelo, stock_min, activo, creado_por) "
                       "VALUES (:p,:categoria,:control,:unidad,:codigo,:marca,:modelo,:stock_min,:activo,:o) ON DUPLICATE KEY UPDATE "
                       "categoria=VALUES(categoria), control=VALUES(control), unidad=VALUES(unidad), codigo=VALUES(codigo), marca=VALUES(marca), "
                       "modelo=VALUES(modelo), stock_min=VALUES(stock_min), activo=VALUES(activo), actualizado=NOW()"),
                  {**ext, "p": pid, "o": _op(request)})
    archivos = [x for x in f.getlist("fotos") if getattr(x, "filename", "")]
    n = 0
    try:
        n = await _guardar_fotos(pid, archivos, _op(request)) if archivos else 0
    except ValueError as e:
        return _ir(f"/almacen/catalogo/{pid}", error=f"Producto guardado, pero la foto no: {e}")
    return _ir(f"/almacen/catalogo/{pid}" if f.get("seguir") else "/almacen/catalogo",
               ok="Producto guardado" + (f" con {n} foto{'s' if n != 1 else ''}" if n else ""))


@r.post("/almacen/catalogo/{pid:int}/fotos")
async def producto_fotos(request: Request, pid: int):
    tablas()
    f = await request.form()
    archivos = [x for x in f.getlist("fotos") if getattr(x, "filename", "")]
    if not archivos:
        return _ir(f"/almacen/catalogo/{pid}", error="Toma o elige al menos una foto")
    try:
        n = await _guardar_fotos(pid, archivos, _op(request))
    except ValueError as e:
        return _ir(f"/almacen/catalogo/{pid}", error=str(e))
    return _ir(f"/almacen/catalogo/{pid}", ok=f"{n} foto{'s' if n != 1 else ''} agregada{'s' if n != 1 else ''}" if n else "",
               error="" if n else f"Ya tiene el máximo de {MAX_FOTOS} fotos")


@r.get("/almacen/catalogo/foto/{fid:int}")
def foto(fid: int, t: int = 0):
    x = fila("SELECT producto_id, archivo FROM iw_alm_fotos WHERE id=:i", i=fid)
    if not x:
        return Response(status_code=404)
    nombre = x["archivo"].replace(".jpg", "_t.jpg") if t else x["archivo"]
    ruta = os.path.join(CARPETA, str(x["producto_id"]), os.path.basename(nombre))
    if not os.path.exists(ruta):
        ruta = os.path.join(CARPETA, str(x["producto_id"]), os.path.basename(x["archivo"]))
    if not os.path.exists(ruta):
        return Response(status_code=404)
    return FileResponse(ruta, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=2592000"})


@r.post("/almacen/catalogo/{pid:int}/foto/{fid:int}/principal")
def foto_principal(pid: int, fid: int):
    with engine.begin() as c:
        c.execute(text("UPDATE iw_alm_fotos SET principal=(id=:f) WHERE producto_id=:p"), {"f": fid, "p": pid})
    return _ir(f"/almacen/catalogo/{pid}", ok="Foto principal cambiada")


@r.post("/almacen/catalogo/{pid:int}/foto/{fid:int}/eliminar")
def foto_eliminar(pid: int, fid: int):
    x = fila("SELECT archivo, principal FROM iw_alm_fotos WHERE id=:i AND producto_id=:p", i=fid, p=pid)
    if x:
        for n in (x["archivo"], x["archivo"].replace(".jpg", "_t.jpg")):
            try:
                os.remove(os.path.join(CARPETA, str(pid), os.path.basename(n)))
            except OSError:
                pass
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_alm_fotos WHERE id=:i"), {"i": fid})
            if x["principal"]:
                c.execute(text("UPDATE iw_alm_fotos SET principal=1 WHERE producto_id=:p ORDER BY id LIMIT 1"), {"p": pid})
    return _ir(f"/almacen/catalogo/{pid}", ok="Foto eliminada")


@r.post("/almacen/catalogo/{pid:int}/eliminar")
def producto_eliminar(pid: int):
    if valor("SELECT COUNT(*) FROM almacen WHERE productoid=:i", i=pid):
        with engine.begin() as c:
            c.execute(text("UPDATE iw_alm_productos SET activo=0 WHERE producto_id=:i"), {"i": pid})
        return _ir("/almacen/catalogo", ok="Tiene stock registrado: quedó desactivado en vez de eliminarse")
    for x in filas("SELECT id FROM iw_alm_fotos WHERE producto_id=:p", p=pid):
        foto_eliminar(pid, int(x["id"]))
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_alm_productos WHERE producto_id=:i"), {"i": pid})
        c.execute(text("DELETE FROM productos WHERE id=:i AND tipo IN ('producto','accesorio')"), {"i": pid})
    return _ir("/almacen/catalogo", ok="Producto eliminado")


# ================================================================ ALMACENES
def _personal():
    return filas("SELECT id, nombre FROM iw_crm_personal WHERE activo=1 AND COALESCE(interno,1)=1 ORDER BY nombre")


@r.get("/almacen/almacenes")
def almacenes(request: Request):
    tablas()
    lista = [dict(x) for x in filas(
        "SELECT a.*, p.nombre responsable, (SELECT COUNT(*) FROM iw_alm_ubicaciones u WHERE u.almacen_id=a.id) nubic "
        "FROM iw_almacenes a LEFT JOIN iw_crm_personal p ON p.id=a.responsable_id ORDER BY a.activo DESC, FIELD(a.tipo,'principal','zona','cuadrilla','movil'), a.nombre")]
    for x in lista:
        x["tipo_txt"] = TIPO_ALM_TXT.get(x["tipo"], x["tipo"])
    return _pagina(request, "alm_almacenes.html", titulo="Almacenes", lista=lista)


@r.get("/almacen/almacenes/nuevo")
@r.get("/almacen/almacenes/{aid:int}")
def almacen_ver(request: Request, aid: int = 0):
    tablas()
    v = {"tipo": "principal", "activo": 1}
    ubic = ""
    if aid:
        x = fila("SELECT * FROM iw_almacenes WHERE id=:i", i=aid)
        if not x:
            return _ir("/almacen/almacenes", error="Ese almacén no existe")
        v = dict(x)
        ubic = "\n".join(u["nombre"] for u in filas("SELECT nombre FROM iw_alm_ubicaciones WHERE almacen_id=:a ORDER BY orden, id", a=aid))
    return _pagina(request, "alm_almacen.html", titulo=("Editar almacén" if aid else "Nuevo almacén"), v=v, aid=aid, ubic=ubic,
                   tipos=TIPOS_ALM, personal=_personal())


@r.post("/almacen/almacenes/nuevo")
@r.post("/almacen/almacenes/{aid:int}")
async def almacen_guardar(request: Request, aid: int = 0):
    tablas()
    f = await request.form()
    d = {"nombre": _txt(f.get("nombre"), 100), "tipo": str(f.get("tipo") or "principal"), "responsable_id": int(_num(f.get("responsable_id"))),
         "direccion": _txt(f.get("direccion"), 255), "notas": str(f.get("notas") or "").strip()[:2000], "activo": 1 if f.get("activo") else 0}
    if not d["nombre"]:
        return _ir(f"/almacen/almacenes/{aid or 'nuevo'}", error="Escribe el nombre del almacén")
    if d["tipo"] not in TIPO_ALM_TXT:
        d["tipo"] = "principal"
    if valor("SELECT id FROM iw_almacenes WHERE nombre=:n AND id<>:i", n=d["nombre"], i=aid):
        return _ir(f"/almacen/almacenes/{aid or 'nuevo'}", error="Ya existe un almacén con ese nombre")
    ubic = []
    for linea in str(f.get("ubicaciones") or "").splitlines():
        t = _txt(linea, 80)
        if t and t not in ubic:
            ubic.append(t)
    with engine.begin() as c:
        if aid:
            c.execute(text("UPDATE iw_almacenes SET nombre=:nombre, tipo=:tipo, responsable_id=:responsable_id, direccion=:direccion, "
                           "notas=:notas, activo=:activo WHERE id=:id"), {**d, "id": aid})
        else:
            aid = int(c.execute(text("INSERT INTO iw_almacenes (nombre, tipo, responsable_id, direccion, notas, activo, creado_por) "
                                     "VALUES (:nombre,:tipo,:responsable_id,:direccion,:notas,:activo,:o)"), {**d, "o": _op(request)}).lastrowid)
        actuales = {x[1]: x[0] for x in c.execute(text("SELECT id, nombre FROM iw_alm_ubicaciones WHERE almacen_id=:a"), {"a": aid}).fetchall()}
        for i, n in enumerate(ubic):
            if n in actuales:
                c.execute(text("UPDATE iw_alm_ubicaciones SET orden=:o WHERE id=:i"), {"o": i, "i": actuales.pop(n)})
            else:
                c.execute(text("INSERT INTO iw_alm_ubicaciones (almacen_id, nombre, orden) VALUES (:a,:n,:o)"), {"a": aid, "n": n, "o": i})
        for uid in actuales.values():  # todavía no hay stock por ubicación: se pueden quitar
            c.execute(text("DELETE FROM iw_alm_ubicaciones WHERE id=:i"), {"i": uid})
    return _ir("/almacen/almacenes", ok="Almacén guardado")


@r.post("/almacen/almacenes/{aid:int}/eliminar")
def almacen_eliminar(aid: int):
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_alm_ubicaciones WHERE almacen_id=:a"), {"a": aid})
        c.execute(text("DELETE FROM iw_almacenes WHERE id=:a"), {"a": aid})
    return _ir("/almacen/almacenes", ok="Almacén eliminado")
