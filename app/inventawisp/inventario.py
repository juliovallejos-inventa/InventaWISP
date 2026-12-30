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

from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
CARPETA = "/archivos/almacen/productos"
CONTROLES = [("serie", "Por serie / MAC (ONU, router…)"), ("cantidad", "Por cantidad (conectores, cajas…)"), ("metros", "Por metros (cable)")]
CONTROL_TXT = {"serie": "Serie", "cantidad": "Cantidad", "metros": "Metros"}
UNIDADES = ["unidades", "metros", "rollos", "cajas", "kg", "litros", "pares", "juegos"]
CATEGORIAS = ["Equipos (ONU / Router)", "Cables y fibra", "Conectores y empalmes", "Cajas y splitters", "Herrajes y ferretería",
              "Herramientas", "Equipos de medición", "EPP y uniformes", "Otros"]
A_CARGO = ("Herramientas", "Equipos de medición", "EPP y uniformes")
TIPOS_ALM = [("principal", "Principal"), ("zona", "Zona / POP"), ("movil", "Móvil de técnico"), ("cuadrilla", "Cuadrilla")]
TIPO_ALM_TXT = dict(TIPOS_ALM)
MAX_FOTOS = 8


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_productos (producto_id INT PRIMARY KEY, categoria VARCHAR(60) NOT NULL DEFAULT '', "
            "control VARCHAR(10) NOT NULL DEFAULT 'cantidad', unidad VARCHAR(20) NOT NULL DEFAULT 'unidades', codigo VARCHAR(60) NOT NULL DEFAULT '', "
            "marca VARCHAR(80) NOT NULL DEFAULT '', modelo VARCHAR(80) NOT NULL DEFAULT '', stock_min DECIMAL(12,2) NOT NULL DEFAULT 0, "
            "activo TINYINT NOT NULL DEFAULT 1, creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "actualizado DATETIME NULL) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_categorias (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(60) NOT NULL, orden INT NOT NULL DEFAULT 0, "
            "UNIQUE KEY u_n (nombre)) DEFAULT CHARSET=utf8mb4"))
        if not c.execute(text("SELECT COUNT(*) FROM iw_alm_categorias")).scalar():
            usadas = [x[0] for x in c.execute(text("SELECT DISTINCT categoria FROM iw_alm_productos WHERE categoria<>''")).fetchall()] \
                if c.execute(text("SHOW TABLES LIKE 'iw_alm_productos'")).first() else []
            for i, n in enumerate(dict.fromkeys(CATEGORIAS + usadas)):
                c.execute(text("INSERT IGNORE INTO iw_alm_categorias (nombre, orden) VALUES (:n,:o)"), {"n": n, "o": i})
        # categorías «a cargo»: el técnico las tiene en custodia y las devuelve (no se gastan en un trabajo)
        nueva = not c.execute(text("SHOW COLUMNS FROM iw_alm_categorias LIKE 'a_cargo'")).first()
        c.execute(text("ALTER TABLE iw_alm_categorias ADD COLUMN IF NOT EXISTS a_cargo TINYINT NOT NULL DEFAULT 0"))
        if nueva:
            for n in A_CARGO:
                c.execute(text("UPDATE iw_alm_categorias SET a_cargo=1 WHERE nombre=:n"), {"n": n})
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
        c.execute(text("ALTER TABLE iw_alm_productos ADD COLUMN IF NOT EXISTS costo_prom DECIMAL(12,4) NOT NULL DEFAULT 0"))


PASOS = [("almacenes", "Almacenes", "/almacen/almacenes", "fa-warehouse", "Crea cada almacén con su responsable y ubicaciones"),
         ("proveedores", "Proveedores", "/almacen/proveedores", "fa-truck", "A quién le compras"),
         ("catalogo", "Catálogo y carretes", "/almacen/catalogo", "fa-box", "Cada producto una vez, con foto y cómo se controla; "
          "los que van por metros llevan debajo sus carretes (pestaña Carretes y retazos)"),
         ("conteo", "Conteo", "/almacen/conteos", "fa-barcode", "Cuenta lo que hay en cada almacén"),
         ("kardex", "Kardex", "/almacen/kardex", "fa-right-left", "Ingresos, entregas a técnicos, devoluciones, traslados y salidas; "
          "cada uno queda en la tarjeta Kardex del producto")]


def _pasos(actual: str) -> list[dict]:
    """Guía 1→6 arriba de cada pantalla de Almacén: cuántos hay registrados en cada paso."""
    def n(sql):
        try:
            return int(valor(sql) or 0)
        except Exception:  # noqa: BLE001 (tabla aún no creada)
            return 0
    cuenta = {"almacenes": n("SELECT COUNT(*) FROM iw_almacenes WHERE activo=1"), "proveedores": n("SELECT COUNT(*) FROM proveedores"),
              "catalogo": n("SELECT COUNT(*) FROM iw_alm_productos WHERE activo=1"),
              
              "conteo": n("SELECT COUNT(*) FROM iw_alm_conteos WHERE estado<>'anulado'"),
              "kardex": n("SELECT COUNT(*) FROM iw_alm_movs WHERE estado<>'anulado'")}
    return [{"k": k, "t": t, "u": u, "i": i, "d": d, "n": cuenta[k], "on": k == actual} for k, t, u, i, d in PASOS]


def _pagina(request, nombre, **ctx):
    from .main import pagina
    if "paso" in ctx:
        ctx["pasos"] = _pasos(ctx.pop("paso"))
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
    """Stock total de cada producto según el Kardex (todos los almacenes, incluidos los móviles)."""
    from . import kardex
    return kardex.stock_total()


def _stock_mikrowisp() -> dict[int, float]:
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


def _categorias() -> list[str]:
    return [x["nombre"] for x in filas("SELECT nombre FROM iw_alm_categorias ORDER BY orden, nombre")]


@r.get("/almacen/catalogo/categorias")
def categorias(request: Request):
    tablas()
    lista = filas("SELECT c.id, c.nombre, c.orden, c.a_cargo, (SELECT COUNT(*) FROM iw_alm_productos e WHERE e.categoria=c.nombre) n "
                  "FROM iw_alm_categorias c ORDER BY c.orden, c.nombre")
    sin = int(valor("SELECT COUNT(*) FROM productos p LEFT JOIN iw_alm_productos e ON e.producto_id=p.id "
                    "WHERE p.tipo IN ('producto','accesorio') AND COALESCE(e.categoria,'')=''") or 0)
    return _pagina(request, "alm_categorias.html", paso="catalogo", titulo="Categorías", lista=lista, sin=sin)


@r.post("/almacen/catalogo/categorias")
@r.post("/almacen/catalogo/categorias/{kid:int}")
async def categoria_guardar(request: Request, kid: int = 0):
    tablas()
    f = await request.form()
    nombre = _txt(f.get("nombre"), 60)
    if not nombre:
        return _ir("/almacen/catalogo/categorias", error="Escribe el nombre de la categoría")
    if valor("SELECT id FROM iw_alm_categorias WHERE nombre=:n AND id<>:i", n=nombre, i=kid):
        return _ir("/almacen/catalogo/categorias", error=f"Ya existe la categoría «{nombre}»")
    orden = int(_num(f.get("orden"), 0))
    ac = 1 if f.get("a_cargo") else 0
    with engine.begin() as c:
        if kid:
            ant = c.execute(text("SELECT nombre FROM iw_alm_categorias WHERE id=:i"), {"i": kid}).scalar()
            c.execute(text("UPDATE iw_alm_categorias SET nombre=:n, orden=:o, a_cargo=:ac WHERE id=:i"), {"n": nombre, "o": orden, "ac": ac, "i": kid})
            if ant and ant != nombre:  # los productos siguen en la categoría renombrada
                c.execute(text("UPDATE iw_alm_productos SET categoria=:n WHERE categoria=:a"), {"n": nombre, "a": ant})
        else:
            orden = orden or int(c.execute(text("SELECT COALESCE(MAX(orden),0)+1 FROM iw_alm_categorias")).scalar())
            c.execute(text("INSERT INTO iw_alm_categorias (nombre, orden, a_cargo) VALUES (:n,:o,:ac)"), {"n": nombre, "o": orden, "ac": ac})
    return _ir("/almacen/catalogo/categorias", ok="Categoría guardada")


@r.post("/almacen/catalogo/categorias/{kid:int}/eliminar")
def categoria_eliminar(kid: int):
    n = valor("SELECT nombre FROM iw_alm_categorias WHERE id=:i", i=kid)
    if n and valor("SELECT COUNT(*) FROM iw_alm_productos WHERE categoria=:n", n=n):
        return _ir("/almacen/catalogo/categorias", error=f"«{n}» tiene productos: muévelos a otra categoría antes de eliminarla")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_alm_categorias WHERE id=:i"), {"i": kid})
    return _ir("/almacen/catalogo/categorias", ok="Categoría eliminada")


@r.get("/almacen/catalogo")
def catalogo(request: Request, cat: str = "", ver: str = "activos"):
    tablas()
    lista = [dict(x) for x in filas(
        "SELECT p.id, p.producto, p.tipo, p.medida, p.costo, e.categoria, e.control, e.unidad, e.codigo, e.marca, e.modelo, e.stock_min, "
        "COALESCE(e.activo,1) activo FROM productos p LEFT JOIN iw_alm_productos e ON e.producto_id=p.id "
        "WHERE p.tipo IN ('producto','accesorio') ORDER BY p.producto")]
    st, fts = _stock(), _fotos([x["id"] for x in lista])
    cats = _categorias()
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
    return _pagina(request, "alm_catalogo.html", paso="catalogo", titulo="Catálogo de productos", lista=lista, cats=cats, cat=cat, ver=ver,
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
    return _pagina(request, "alm_producto.html", paso="catalogo", titulo=("Editar producto" if pid else "Nuevo producto"), v=v, pid=pid,
                   fotos=_fotos([pid]).get(pid, []) if pid else [], controles=CONTROLES, unidades=UNIDADES,
                   categorias=_categorias(), stock=_stock().get(pid, 0) if pid else 0, max_fotos=MAX_FOTOS)


async def _guardar_fotos(pid: int, archivos, op: int, tabla: str = "iw_alm_fotos", col: str = "producto_id", carpeta_base: str = CARPETA) -> int:
    from .fotos import optimizar
    from PIL import Image
    ya = int(valor(f"SELECT COUNT(*) FROM {tabla} WHERE {col}=:p", p=pid) or 0)
    carpeta = os.path.join(carpeta_base, str(pid))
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
            c.execute(text(f"INSERT INTO {tabla} ({col}, archivo, principal, subido_por) VALUES (:p,:a,:pr,:o)"),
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
    if ext["categoria"] and ext["categoria"] not in _categorias():
        return _ir(f"/almacen/catalogo/{pid or 'nuevo'}", error="Elige una categoría de la lista (se crean en la pestaña Categorías)")
    if ext["codigo"] and valor("SELECT producto_id FROM iw_alm_productos WHERE codigo=:c AND producto_id<>:p", c=ext["codigo"], p=pid):
        return _ir(f"/almacen/catalogo/{pid or 'nuevo'}", error=f"El código {ext['codigo']} ya lo tiene otro producto")
    from . import kardex
    antes = float(valor("SELECT costo FROM productos WHERE id=:i", i=pid) or 0) if pid else 0.0
    con_kardex = kardex.listo()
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
        if con_kardex and (base["costo"] != antes or not valor("SELECT costo_prom FROM iw_alm_productos WHERE producto_id=:p", p=pid)):
            kardex.precio_referencial(c, pid, base["costo"], antes)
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
    return filas("SELECT id, nombre FROM iw_crm_personal WHERE activo=1 AND interno=0 ORDER BY nombre")


@r.get("/almacen/almacenes")
def almacenes(request: Request):
    tablas()
    lista = [dict(x) for x in filas(
        "SELECT a.*, p.nombre responsable, (SELECT COUNT(*) FROM iw_alm_ubicaciones u WHERE u.almacen_id=a.id) nubic "
        "FROM iw_almacenes a LEFT JOIN iw_crm_personal p ON p.id=a.responsable_id ORDER BY a.activo DESC, FIELD(a.tipo,'principal','zona','cuadrilla','movil'), a.nombre")]
    for x in lista:
        x["tipo_txt"] = TIPO_ALM_TXT.get(x["tipo"], x["tipo"])
    return _pagina(request, "alm_almacenes.html", paso="almacenes", titulo="Almacenes", lista=lista)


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
    return _pagina(request, "alm_almacen.html", paso="almacenes", titulo=("Editar almacén" if aid else "Nuevo almacén"), v=v, aid=aid, ubic=ubic,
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


def _kd():
    """El libro Kardex (tablas listas) para registrar lo que cambia en los carretes."""
    from . import kardex
    kardex.tablas()
    return kardex


# ================================================================ CARRETES (bobinas de drop, carretes de fibra y retazos)
CARP_CAR = "/archivos/almacen/catalogo/carretes"
EST_CAR = {"disponible": "Disponible", "en_uso": "En uso", "agotado": "Agotado", "baja": "De baja"}


@una_vez
def tablas_carretes():
    tablas()
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_carretes (id INT AUTO_INCREMENT PRIMARY KEY, etiqueta VARCHAR(40) NOT NULL, producto_id INT NOT NULL, "
            "almacen_id INT NOT NULL DEFAULT 0, ubicacion VARCHAR(80) NOT NULL DEFAULT '', metros_ini DECIMAL(12,2) NOT NULL DEFAULT 0, "
            "metros DECIMAL(12,2) NOT NULL DEFAULT 0, marca_ini DECIMAL(12,2) NULL, marca_fin DECIMAL(12,2) NULL, es_retazo TINYINT NOT NULL DEFAULT 0, "
            "origen_id INT NOT NULL DEFAULT 0, estado VARCHAR(12) NOT NULL DEFAULT 'disponible', notas TEXT, creado_por INT NOT NULL DEFAULT 0, "
            "creado DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY u_et (etiqueta), KEY k_p (producto_id), KEY k_a (almacen_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_carrete_mov (id INT AUTO_INCREMENT PRIMARY KEY, carrete_id INT NOT NULL, tipo VARCHAR(12) NOT NULL, "
            "metros DECIMAL(12,2) NOT NULL DEFAULT 0, saldo DECIMAL(12,2) NOT NULL DEFAULT 0, detalle VARCHAR(255) NOT NULL DEFAULT '', "
            "op INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY k_c (carrete_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_carrete_fotos (id INT AUTO_INCREMENT PRIMARY KEY, carrete_id INT NOT NULL, archivo VARCHAR(120) NOT NULL, "
            "principal TINYINT NOT NULL DEFAULT 0, subido_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY k_c (carrete_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("ALTER TABLE iw_alm_carretes ADD COLUMN IF NOT EXISTS mov_id INT NOT NULL DEFAULT 0"))


def _mov(c, cid, tipo, metros, saldo, detalle, op):
    c.execute(text("INSERT INTO iw_alm_carrete_mov (carrete_id, tipo, metros, saldo, detalle, op) VALUES (:c,:t,:m,:s,:d,:o)"),
              {"c": cid, "t": tipo, "m": metros, "s": saldo, "d": detalle[:255], "o": op})


def _prod_metros():
    return filas("SELECT p.id, p.producto FROM productos p JOIN iw_alm_productos e ON e.producto_id=p.id "
                 "WHERE e.control='metros' AND e.activo=1 ORDER BY p.producto")


def _almacenes_act():
    return filas("SELECT id, nombre FROM iw_almacenes WHERE activo=1 ORDER BY nombre")


def _sugerir_etiqueta(pid: int, retazo: bool = False) -> str:
    nom = valor("SELECT producto FROM productos WHERE id=:i", i=pid) or "CAR"
    pal = [w for w in "".join(ch if ch.isalnum() else " " for ch in nom.upper()).split() if w not in ("DE", "DEL", "LA", "EL", "CABLE")]
    pref = ("R-" if retazo else "") + ("".join(w[0] for w in pal[:2] if not w.isdigit()) + "".join(w for w in pal if w.isdigit())[:3] or "CAR")
    n = 1
    while valor("SELECT id FROM iw_alm_carretes WHERE etiqueta=:e", e=f"{pref}-{n:03d}"):
        n += 1
    return f"{pref}-{n:03d}"


@r.get("/almacen/catalogo/carretes")
def carretes(request: Request, prod: int = 0, alm: int = 0, ver: str = "vigentes"):
    tablas_carretes()
    cond, p = ["1=1"], {}
    if prod:
        cond.append("c.producto_id=:p"); p["p"] = prod
    if alm:
        cond.append("c.almacen_id=:a"); p["a"] = alm
    if ver != "todos":
        cond.append("c.estado IN ('disponible','en_uso')")
    lista = [dict(x) for x in filas(
        "SELECT c.*, pr.producto, a.nombre almacen, o.etiqueta origen, (SELECT f.id FROM iw_alm_carrete_fotos f WHERE f.carrete_id=c.id "
        "ORDER BY f.principal DESC, f.id LIMIT 1) foto FROM iw_alm_carretes c LEFT JOIN productos pr ON pr.id=c.producto_id "
        "LEFT JOIN iw_almacenes a ON a.id=c.almacen_id LEFT JOIN iw_alm_carretes o ON o.id=c.origen_id "
        f"WHERE {' AND '.join(cond)} ORDER BY pr.producto, c.es_retazo, c.etiqueta", **p)]
    tot = [dict(x) for x in filas(
        "SELECT pr.id, pr.producto, SUM(c.metros) metros, SUM(c.es_retazo=0) carretes, SUM(c.es_retazo=1) retazos, e.stock_min "
        "FROM iw_alm_carretes c JOIN productos pr ON pr.id=c.producto_id LEFT JOIN iw_alm_productos e ON e.producto_id=pr.id "
        "WHERE c.estado IN ('disponible','en_uso') GROUP BY pr.id ORDER BY pr.producto")]
    for x in lista:
        x["pct"] = max(0, min(100, round(float(x["metros"] or 0) * 100 / float(x["metros_ini"] or 1)))) if x["metros_ini"] else 0
        x["est_txt"] = EST_CAR.get(x["estado"], x["estado"])
    return _pagina(request, "alm_carretes.html", paso="catalogo", titulo="Carretes y retazos", lista=lista, tot=tot, prods=_prod_metros(),
                   alms=_almacenes_act(), prod=prod, alm=alm, ver=ver)


@r.get("/almacen/catalogo/carretes/nuevo")
@r.get("/almacen/catalogo/carretes/{cid:int}")
def carrete_ver(request: Request, cid: int = 0, prod: int = 0, origen: int = 0):
    tablas_carretes()
    v = {"producto_id": prod, "almacen_id": 0, "estado": "disponible", "es_retazo": 0, "origen_id": 0}
    movs, fotos_, hijos = [], [], []
    if cid:
        x = fila("SELECT c.*, pr.producto FROM iw_alm_carretes c LEFT JOIN productos pr ON pr.id=c.producto_id WHERE c.id=:i", i=cid)
        if not x:
            return _ir("/almacen/catalogo/carretes", error="Ese carrete no existe")
        v = dict(x)
        movs = filas("SELECT m.*, l.nombre quien FROM iw_alm_carrete_mov m LEFT JOIN login l ON l.id=m.op WHERE m.carrete_id=:c ORDER BY m.id DESC", c=cid)
        fotos_ = filas("SELECT * FROM iw_alm_carrete_fotos WHERE carrete_id=:c ORDER BY principal DESC, id", c=cid)
        hijos = filas("SELECT id, etiqueta, metros, estado FROM iw_alm_carretes WHERE origen_id=:c ORDER BY id", c=cid)
    elif origen:
        o = fila("SELECT * FROM iw_alm_carretes WHERE id=:i", i=origen)
        if o:
            v.update({"producto_id": o["producto_id"], "almacen_id": o["almacen_id"], "es_retazo": 1, "origen_id": origen,
                      "origen": o["etiqueta"], "origen_metros": o["metros"]})
    if not cid and v.get("producto_id"):
        v["etiqueta"] = _sugerir_etiqueta(int(v["producto_id"]), bool(v["es_retazo"]))
    return _pagina(request, "alm_carrete.html", paso="catalogo", titulo=(f"Carrete {v.get('etiqueta')}" if cid else ("Nuevo retazo" if v["es_retazo"] else "Nuevo carrete")),
                   v=v, cid=cid, prods=_prod_metros(), alms=_almacenes_act(), movs=movs, fotos=fotos_, hijos=hijos, est=EST_CAR, max_fotos=MAX_FOTOS)


@r.get("/almacen/catalogo/carretes/etiqueta")
def carrete_etiqueta(prod: int, retazo: int = 0):
    tablas_carretes()
    return {"etiqueta": _sugerir_etiqueta(prod, bool(retazo))}


@r.post("/almacen/catalogo/carretes/nuevo")
async def carrete_crear(request: Request):
    kd = _kd()
    f = await request.form()
    op = _op(request)
    pid, origen = int(_num(f.get("producto_id"))), int(_num(f.get("origen_id")))
    et = _txt(f.get("etiqueta"), 40).upper()
    metros = round(_num(f.get("metros")), 2)
    volver = "/almacen/catalogo/carretes/nuevo" + (f"?origen={origen}" if origen else f"?prod={pid}" if pid else "")
    if not pid or not valor("SELECT 1 FROM iw_alm_productos WHERE producto_id=:p AND control='metros'", p=pid):
        return _ir(volver, error="Elige el producto (en el Catálogo debe estar «Por metros»)")
    if not et:
        et = _sugerir_etiqueta(pid, bool(origen))
    if valor("SELECT id FROM iw_alm_carretes WHERE etiqueta=:e", e=et):
        return _ir(volver, error=f"La etiqueta {et} ya existe")
    if metros <= 0:
        return _ir(volver, error="Pon los metros que tiene")
    mi, mf = f.get("marca_ini"), f.get("marca_fin")
    d = {"e": et, "p": pid, "a": int(_num(f.get("almacen_id"))), "u": _txt(f.get("ubicacion"), 80), "mi": metros, "m": metros,
         "ki": round(_num(mi), 2) if str(mi or "").strip() else None, "kf": round(_num(mf), 2) if str(mf or "").strip() else None,
         "r": 1 if origen else 0, "o": origen, "n": str(f.get("notas") or "").strip()[:2000], "op": op}
    with engine.begin() as c:
        if origen:
            o = c.execute(text("SELECT etiqueta, metros, almacen_id FROM iw_alm_carretes WHERE id=:i FOR UPDATE"), {"i": origen}).mappings().first()
            if not o:
                return _ir("/almacen/catalogo/carretes", error="El carrete de origen no existe")
            if metros > float(o["metros"]) + 0.001:
                return _ir(volver, error=f"El carrete {o['etiqueta']} solo tiene {float(o['metros']):g} m")
        cid = int(c.execute(text(
            "INSERT INTO iw_alm_carretes (etiqueta, producto_id, almacen_id, ubicacion, metros_ini, metros, marca_ini, marca_fin, es_retazo, origen_id, notas, creado_por) "
            "VALUES (:e,:p,:a,:u,:mi,:m,:ki,:kf,:r,:o,:n,:op)"), d).lastrowid)
        if origen:
            saldo = round(float(o["metros"]) - metros, 2)
            c.execute(text("UPDATE iw_alm_carretes SET metros=:s, estado=IF(:s<=0,'agotado',estado) WHERE id=:i"), {"s": saldo, "i": origen})
            _mov(c, origen, "retazo", -metros, saldo, f"Se cortó el retazo {et}", op)
            _mov(c, cid, "alta", metros, metros, f"Retazo cortado de {o['etiqueta']}", op)
            if int(o["almacen_id"]) != d["a"]:  # el retazo se lleva a otro almacén (las dos líneas quedan con el retazo)
                kd.kx(c, int(o["almacen_id"]), pid, "traslado", -metros, f"Retazo {et} de {o['etiqueta']}", op, carrete_id=cid)
                kd.kx(c, d["a"], pid, "traslado", metros, f"Retazo {et} de {o['etiqueta']}", op, carrete_id=cid)
        else:
            _mov(c, cid, "alta", metros, metros, "Registro inicial" + (f" · marca {d['ki']:g}" if d["ki"] is not None else ""), op)
            kd.kx(c, d["a"], pid, "inicial", metros, f"Carrete {et} (registro)", op, carrete_id=cid)
    archivos = [x for x in f.getlist("fotos") if getattr(x, "filename", "")]
    n = await _guardar_fotos(cid, archivos, op, "iw_alm_carrete_fotos", "carrete_id", CARP_CAR) if archivos else 0
    return _ir("/almacen/catalogo/carretes/nuevo?prod=%d" % pid if f.get("otro") else "/almacen/catalogo/carretes",
               ok=f"{'Retazo' if origen else 'Carrete'} {et} registrado" + (f" con foto" if n else ""))


@r.post("/almacen/catalogo/carretes/{cid:int}")
async def carrete_guardar(request: Request, cid: int):
    """Datos generales, traslado y ajuste de metros (con motivo) de un carrete ya registrado."""
    kd = _kd()
    f = await request.form()
    op = _op(request)
    x = fila("SELECT * FROM iw_alm_carretes WHERE id=:i", i=cid)
    if not x:
        return _ir("/almacen/catalogo/carretes", error="Ese carrete no existe")
    alm = int(_num(f.get("almacen_id")))
    nuevo_m = round(_num(f.get("metros"), float(x["metros"])), 2)
    motivo = _txt(f.get("motivo"), 150)
    estado = str(f.get("estado") or x["estado"])
    estado = estado if estado in EST_CAR else x["estado"]
    if abs(nuevo_m - float(x["metros"])) > 0.001 and not motivo:
        return _ir(f"/almacen/catalogo/carretes/{cid}", error="Para cambiar los metros escribe el motivo (medición, merma, error…)")
    mf = f.get("marca_fin")
    with engine.begin() as c:
        if alm != int(x["almacen_id"]):
            de = valor("SELECT nombre FROM iw_almacenes WHERE id=:i", i=x["almacen_id"]) or "sin almacén"
            a_ = valor("SELECT nombre FROM iw_almacenes WHERE id=:i", i=alm) or "sin almacén"
            _mov(c, cid, "traslado", 0, float(x["metros"]), f"De {de} a {a_}", op)
        if abs(nuevo_m - float(x["metros"])) > 0.001:
            _mov(c, cid, "ajuste", round(nuevo_m - float(x["metros"]), 2), nuevo_m, motivo, op)
            if nuevo_m <= 0 and estado in ("disponible", "en_uso"):
                estado = "agotado"
        if estado != x["estado"]:
            _mov(c, cid, "estado", 0, nuevo_m, f"{EST_CAR.get(x['estado'], x['estado'])} → {EST_CAR[estado]}", op)
        # Kardex: lo que el carrete aporta al stock (0 si está de baja) en su almacén
        pid, a0 = int(x["producto_id"]), int(x["almacen_id"])
        b0 = float(x["metros"]) if x["estado"] != "baja" else 0.0
        b1 = nuevo_m if estado != "baja" else 0.0
        if alm != a0 and b0:
            kd.kx(c, a0, pid, "traslado", -b0, f"Carrete {x['etiqueta']} a otro almacén", op, carrete_id=cid)
            kd.kx(c, alm, pid, "traslado", b0, f"Carrete {x['etiqueta']}", op, carrete_id=cid)
        if abs(b1 - b0) > 0.001:
            kd.kx(c, alm, pid, "baja" if estado == "baja" and x["estado"] != "baja" else "ajuste", b1 - b0,
                  f"Carrete {x['etiqueta']}: " + (motivo or f"{EST_CAR.get(x['estado'], x['estado'])} → {EST_CAR[estado]}"), op, carrete_id=cid)
        c.execute(text("UPDATE iw_alm_carretes SET almacen_id=:a, ubicacion=:u, metros=:m, estado=:e, notas=:n, "
                       "marca_fin=:kf WHERE id=:i"),
                  {"a": alm, "u": _txt(f.get("ubicacion"), 80), "m": nuevo_m, "e": estado, "n": str(f.get("notas") or "").strip()[:2000],
                   "kf": round(_num(mf), 2) if str(mf or "").strip() else x["marca_fin"], "i": cid})
    archivos = [y for y in f.getlist("fotos") if getattr(y, "filename", "")]
    if archivos:
        await _guardar_fotos(cid, archivos, op, "iw_alm_carrete_fotos", "carrete_id", CARP_CAR)
    return _ir(f"/almacen/catalogo/carretes/{cid}", ok="Guardado")


@r.post("/almacen/catalogo/carretes/{cid:int}/descargar")
async def carrete_descargar(request: Request, cid: int):
    """Descarga lo usado: por metros o por la marca de metraje final (diferencia con la última marca)."""
    kd = _kd()
    f = await request.form()
    op = _op(request)
    destino = _txt(f.get("destino"), 150)
    with engine.begin() as c:
        x = c.execute(text("SELECT * FROM iw_alm_carretes WHERE id=:i FOR UPDATE"), {"i": cid}).mappings().first()
        if not x:
            return _ir("/almacen/catalogo/carretes", error="Ese carrete no existe")
        marca = str(f.get("marca") or "").strip()
        ult = x["marca_fin"] if x["marca_fin"] is not None else x["marca_ini"]
        if marca:
            if ult is None:
                return _ir(f"/almacen/catalogo/carretes/{cid}", error="Este carrete no tiene marca de inicio: descarga por metros")
            usados = round(abs(_num(marca) - float(ult)), 2)
        else:
            usados = round(_num(f.get("metros")), 2)
        if usados <= 0:
            return _ir(f"/almacen/catalogo/carretes/{cid}", error="Pon los metros usados o la marca de metraje final")
        if usados > float(x["metros"]) + 0.001:
            return _ir(f"/almacen/catalogo/carretes/{cid}", error=f"Solo quedan {float(x['metros']):g} m en este carrete")
        if not destino:
            return _ir(f"/almacen/catalogo/carretes/{cid}", error="Escribe en qué se usó (cliente, orden, tramo…)")
        saldo = round(float(x["metros"]) - usados, 2)
        det = destino + (f" · marca {float(ult):g} → {_num(marca):g}" if marca else "")
        c.execute(text("UPDATE iw_alm_carretes SET metros=:s, marca_fin=COALESCE(:k, marca_fin), "
                       "estado=IF(:s<=0,'agotado',IF(estado='disponible','en_uso',estado)) WHERE id=:i"),
                  {"s": saldo, "k": round(_num(marca), 2) if marca else None, "i": cid})
        _mov(c, cid, "consumo", -usados, saldo, det, op)
        kd.kx(c, int(x["almacen_id"]), int(x["producto_id"]), "salida", -usados, f"Carrete {x['etiqueta']}: {det}", op, carrete_id=cid)
    archivos = [y for y in f.getlist("fotos") if getattr(y, "filename", "")]
    if archivos:
        await _guardar_fotos(cid, archivos, op, "iw_alm_carrete_fotos", "carrete_id", CARP_CAR)
    return _ir(f"/almacen/catalogo/carretes/{cid}", ok=f"Descargados {usados:g} m; quedan {saldo:g} m")


@r.post("/almacen/catalogo/carretes/{cid:int}/terminar")
def carrete_terminar(request: Request, cid: int):
    """«Se terminó» (Julio 23/12): cierra el carrete y da por usado lo que quedaba, a nombre de quien lo tiene. Sin liquidar metros."""
    kd = _kd()
    op = _op(request)
    volver = f"/almacen/catalogo/carretes/{cid}"
    with engine.begin() as c:
        x = c.execute(text("SELECT k.*, a.nombre almacen, a.tipo atipo, p.nombre tecnico FROM iw_alm_carretes k LEFT JOIN iw_almacenes a ON a.id=k.almacen_id "
                           "LEFT JOIN iw_crm_personal p ON p.id=a.responsable_id WHERE k.id=:i FOR UPDATE"), {"i": cid}).mappings().first()
        if not x or x["estado"] not in ("disponible", "en_uso") or float(x["metros"]) <= 0:
            return _ir(volver, error="Ese carrete ya está cerrado")
        quien = x["tecnico"] if x["atipo"] == "movil" and x["tecnico"] else (x["almacen"] or "sin almacén")
        usados, det = round(float(x["metros"]), 2), f"Se terminó · lo tenía {quien}"
        c.execute(text("UPDATE iw_alm_carretes SET metros=0, estado='agotado' WHERE id=:i"), {"i": cid})
        _mov(c, cid, "consumo", -usados, 0, det, op)
        kd.kx(c, int(x["almacen_id"]), int(x["producto_id"]), "salida", -usados, f"Carrete {x['etiqueta']}: {det}", op, carrete_id=cid)
    return _ir(volver, ok=f"Carrete {x['etiqueta']} cerrado: lo usó {quien}")


@r.get("/almacen/catalogo/carretes/foto/{fid:int}")
def carrete_foto(fid: int, t: int = 0):
    x = fila("SELECT carrete_id, archivo FROM iw_alm_carrete_fotos WHERE id=:i", i=fid)
    if not x:
        return Response(status_code=404)
    for nombre in ((x["archivo"].replace(".jpg", "_t.jpg"),) if t else ()) + (x["archivo"],):
        ruta = os.path.join(CARP_CAR, str(x["carrete_id"]), os.path.basename(nombre))
        if os.path.exists(ruta):
            return FileResponse(ruta, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=2592000"})
    return Response(status_code=404)


@r.post("/almacen/catalogo/carretes/{cid:int}/foto/{fid:int}/eliminar")
def carrete_foto_eliminar(cid: int, fid: int):
    x = fila("SELECT archivo, principal FROM iw_alm_carrete_fotos WHERE id=:i AND carrete_id=:c", i=fid, c=cid)
    if x:
        for n in (x["archivo"], x["archivo"].replace(".jpg", "_t.jpg")):
            try:
                os.remove(os.path.join(CARP_CAR, str(cid), os.path.basename(n)))
            except OSError:
                pass
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_alm_carrete_fotos WHERE id=:i"), {"i": fid})
            if x["principal"]:
                c.execute(text("UPDATE iw_alm_carrete_fotos SET principal=1 WHERE carrete_id=:c ORDER BY id LIMIT 1"), {"c": cid})
    return _ir(f"/almacen/catalogo/carretes/{cid}", ok="Foto eliminada")


@r.post("/almacen/catalogo/carretes/{cid:int}/eliminar")
def carrete_eliminar(cid: int):
    _kd()
    if valor("SELECT COUNT(*) FROM iw_alm_kardex WHERE carrete_id=:c AND mov_id>0", c=cid):
        return _ir(f"/almacen/catalogo/carretes/{cid}", error="Este carrete está en un movimiento del Kardex: anula ese movimiento o márcalo «De baja»")
    if valor("SELECT COUNT(*) FROM iw_alm_carretes WHERE origen_id=:c", c=cid) or \
            valor("SELECT COUNT(*) FROM iw_alm_carrete_mov WHERE carrete_id=:c AND tipo NOT IN ('alta','traslado','estado')", c=cid):
        return _ir(f"/almacen/catalogo/carretes/{cid}", error="Tiene movimientos o retazos: márcalo «De baja» en vez de eliminarlo")
    x = fila("SELECT origen_id, metros_ini, etiqueta FROM iw_alm_carretes WHERE id=:i", i=cid)
    for ft in filas("SELECT id FROM iw_alm_carrete_fotos WHERE carrete_id=:c", c=cid):
        carrete_foto_eliminar(cid, int(ft["id"]))
    with engine.begin() as c:
        if x and x["origen_id"]:  # se devuelve el retazo a su carrete
            c.execute(text("UPDATE iw_alm_carretes SET metros=metros+:m, estado=IF(estado='agotado','disponible',estado) WHERE id=:o"),
                      {"m": x["metros_ini"], "o": x["origen_id"]})
            s = valor("SELECT metros FROM iw_alm_carretes WHERE id=:o", o=x["origen_id"])
            _mov(c, x["origen_id"], "ajuste", float(x["metros_ini"]), float(s or 0), f"Se anuló el retazo {x['etiqueta']}", 0)
        c.execute(text("DELETE FROM iw_alm_carrete_mov WHERE carrete_id=:c"), {"c": cid})
        c.execute(text("DELETE FROM iw_alm_kardex WHERE carrete_id=:c AND mov_id=0"), {"c": cid})
        c.execute(text("DELETE FROM iw_alm_carretes WHERE id=:c"), {"c": cid})
    return _ir("/almacen/catalogo/carretes", ok="Eliminado")


# ================================================================ CONTEO DE INVENTARIO (celular + escáner)
@una_vez
def tablas_conteo():
    tablas()
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_conteos (id INT AUTO_INCREMENT PRIMARY KEY, almacen_id INT NOT NULL, nombre VARCHAR(120) NOT NULL DEFAULT '', "
            "estado VARCHAR(10) NOT NULL DEFAULT 'abierto', notas TEXT, creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "cerrado DATETIME NULL, cerrado_por INT NOT NULL DEFAULT 0, KEY k_a (almacen_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_conteo_items (id INT AUTO_INCREMENT PRIMARY KEY, conteo_id INT NOT NULL, producto_id INT NOT NULL, "
            "serie VARCHAR(60) NOT NULL DEFAULT '', cantidad DECIMAL(12,2) NOT NULL DEFAULT 1, ubicacion VARCHAR(80) NOT NULL DEFAULT '', "
            "nota VARCHAR(150) NOT NULL DEFAULT '', op INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "KEY k_c (conteo_id), KEY k_s (serie)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("ALTER TABLE iw_alm_conteos ADD COLUMN IF NOT EXISTS mov_id INT NOT NULL DEFAULT 0"))


def _prod_cat():
    return [dict(x) for x in filas(
        "SELECT p.id, p.producto, COALESCE(e.control, IF(p.tipo='producto','serie','cantidad')) control, "
        "COALESCE(NULLIF(e.unidad,''), NULLIF(p.medida,''), 'unidades') unidad, e.codigo, "
        "(SELECT f.id FROM iw_alm_fotos f WHERE f.producto_id=p.id ORDER BY f.principal DESC, f.id LIMIT 1) foto "
        "FROM productos p LEFT JOIN iw_alm_productos e ON e.producto_id=p.id "
        "WHERE p.tipo IN ('producto','accesorio') AND COALESCE(e.activo,1)=1 ORDER BY p.producto")]


@r.get("/almacen/conteos")
def conteos(request: Request):
    tablas_conteo()
    lista = filas("SELECT c.*, a.nombre almacen, l.nombre quien, (SELECT COUNT(*) FROM iw_alm_conteo_items i WHERE i.conteo_id=c.id) items "
                  "FROM iw_alm_conteos c LEFT JOIN iw_almacenes a ON a.id=c.almacen_id LEFT JOIN login l ON l.id=c.creado_por ORDER BY c.id DESC")
    serie = str(request.query_params.get("serie") or "").strip()[:60]
    hallados = []
    if len(serie) >= 3:
        patron = serie.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        hallados = filas("SELECT i.serie, i.ubicacion, i.creado, p.producto, c.id cid, c.nombre conteo, c.estado, a.nombre almacen, l.nombre quien "
                         "FROM iw_alm_conteo_items i JOIN iw_alm_conteos c ON c.id=i.conteo_id JOIN productos p ON p.id=i.producto_id "
                         "LEFT JOIN iw_almacenes a ON a.id=c.almacen_id LEFT JOIN login l ON l.id=i.op "
                         "WHERE i.serie LIKE :s AND c.estado<>'anulado' ORDER BY i.id DESC LIMIT 50", s=f"%{patron}%")
    return _pagina(request, "alm_conteos.html", paso="conteo", titulo="Conteo de inventario", lista=lista, alms=_almacenes_act(),
                   serie=serie, hallados=hallados)


@r.post("/almacen/conteos/nuevo")
async def conteo_nuevo(request: Request):
    tablas_conteo()
    f = await request.form()
    aid = int(_num(f.get("almacen_id")))
    if not aid:
        return _ir("/almacen/conteos", error="Elige el almacén a contar")
    nombre = _txt(f.get("nombre"), 120) or f"Conteo {datetime.now():%d/%m/%Y}"
    with engine.begin() as c:
        cid = int(c.execute(text("INSERT INTO iw_alm_conteos (almacen_id, nombre, creado_por) VALUES (:a,:n,:o)"),
                            {"a": aid, "n": nombre, "o": _op(request)}).lastrowid)
    return _ir(f"/almacen/conteos/{cid}")


@r.post("/almacen/conteos/{cid:int}/eliminar")
def conteo_eliminar(cid: int):
    """Borra un conteo creado por error: solo si no tiene nada contado ni se aplicó (no toca el stock)."""
    tablas_conteo()
    with engine.begin() as c:
        n = c.execute(text("DELETE FROM iw_alm_conteos WHERE id=:i AND mov_id=0 "
                           "AND NOT EXISTS (SELECT 1 FROM iw_alm_conteo_items t WHERE t.conteo_id=:i)"), {"i": cid}).rowcount
    return _ir("/almacen/conteos", ok="Conteo eliminado") if n else _ir("/almacen/conteos", error="Solo se elimina un conteo que no tenga nada contado")


def _resumen(cid: int):
    return [dict(x) for x in filas(
        "SELECT i.producto_id, p.producto, COALESCE(e.control,'cantidad') control, COALESCE(NULLIF(e.unidad,''),'unidades') unidad, "
        "SUM(i.cantidad) total, COUNT(*) lineas FROM iw_alm_conteo_items i JOIN productos p ON p.id=i.producto_id "
        "LEFT JOIN iw_alm_productos e ON e.producto_id=p.id WHERE i.conteo_id=:c GROUP BY i.producto_id ORDER BY p.producto", c=cid)]


@r.get("/almacen/conteos/{cid:int}")
def conteo_ver(request: Request, cid: int):
    tablas_conteo()
    _kd()
    x = fila("SELECT c.*, a.nombre almacen, m.numero mov_num FROM iw_alm_conteos c LEFT JOIN iw_almacenes a ON a.id=c.almacen_id "
             "LEFT JOIN iw_alm_movs m ON m.id=c.mov_id WHERE c.id=:i", i=cid)
    if not x:
        return _ir("/almacen/conteos", error="Ese conteo no existe")
    res = _resumen(cid)
    ubic = [u["nombre"] for u in filas("SELECT nombre FROM iw_alm_ubicaciones WHERE almacen_id=:a ORDER BY orden, id", a=x["almacen_id"])]
    car = filas("SELECT c.etiqueta, c.metros, p.producto FROM iw_alm_carretes c JOIN productos p ON p.id=c.producto_id "
                "WHERE c.almacen_id=:a AND c.estado IN ('disponible','en_uso') ORDER BY p.producto, c.etiqueta", a=x["almacen_id"])
    alms = filas("SELECT id, nombre FROM iw_almacenes WHERE activo=1 ORDER BY nombre") if x["estado"] == "abierto" and not res else []
    return _pagina(request, "alm_conteo.html", paso="conteo", titulo=x["nombre"], c=x, res=res, prods=_prod_cat(), ubic=ubic, car=car, alms=alms)


def _cant(v) -> str:
    return f"{float(v or 0):.2f}".rstrip("0").rstrip(".")


@r.get("/almacen/conteos/{cid:int}/items.json")
def conteo_items(cid: int):
    """Todos los registros del conteo, del más nuevo al más viejo. La pantalla los pide aparte para abrir rápido en el celular."""
    tablas_conteo()
    return {"items": [
        {"id": i["id"], "pid": i["producto_id"], "producto": i["producto"], "serie": i["serie"], "cantidad": _cant(i["cantidad"]),
         "ubicacion": i["ubicacion"], "quien": i["quien"] or "", "fecha": i["creado"].strftime("%d/%m/%Y %H:%M") if i["creado"] else ""}
        for i in filas("SELECT i.id, i.producto_id, i.serie, i.cantidad, i.ubicacion, i.creado, p.producto, l.nombre quien "
                       "FROM iw_alm_conteo_items i JOIN productos p ON p.id=i.producto_id LEFT JOIN login l ON l.id=i.op "
                       "WHERE i.conteo_id=:c ORDER BY i.id DESC", c=cid)]}


@r.post("/almacen/conteos/{cid:int}/almacen")
async def conteo_almacen(request: Request, cid: int):
    """Cambia el almacén de un conteo abierto mientras no tenga nada contado (Julio 19/12)."""
    f = await request.form()
    aid = int(f.get("almacen_id") or 0)
    tablas_conteo()
    x = fila("SELECT estado FROM iw_alm_conteos WHERE id=:i", i=cid)
    if not x or x["estado"] != "abierto":
        return _ir(f"/almacen/conteos/{cid}", error="Solo se cambia el almacén de un conteo en curso")
    if int(valor("SELECT COUNT(*) FROM iw_alm_conteo_items WHERE conteo_id=:i", i=cid) or 0):
        return _ir(f"/almacen/conteos/{cid}", error="Ya hay productos contados: anula este conteo y crea otro en el almacén correcto")
    if not valor("SELECT id FROM iw_almacenes WHERE id=:a AND activo=1", a=aid):
        return _ir(f"/almacen/conteos/{cid}", error="Elige un almacén")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_alm_conteos SET almacen_id=:a WHERE id=:i"), {"a": aid, "i": cid})
    return _ir(f"/almacen/conteos/{cid}", ok="Almacén cambiado")


@r.post("/almacen/conteos/{cid:int}/item")
async def conteo_item(request: Request, cid: int):
    """Agrega una línea (desde el celular, sin recargar). Devuelve JSON."""
    f = await request.form()
    x = fila("SELECT estado FROM iw_alm_conteos WHERE id=:i", i=cid)
    if not x or x["estado"] != "abierto":
        return {"ok": False, "error": "El conteo ya está cerrado"}
    pid = int(_num(f.get("producto_id")))
    p = next((y for y in _prod_cat() if y["id"] == pid), None)
    if not p:
        return {"ok": False, "error": "Elige el producto"}
    serie = "".join(ch for ch in str(f.get("serie") or "").upper() if ch.isalnum() or ch in ":-")[:60]
    cant = 1.0 if p["control"] == "serie" else round(_num(f.get("cantidad")), 2)
    if p["control"] == "serie":
        if len(serie) < 4:
            return {"ok": False, "error": "Escanea o escribe la serie"}
        dup = fila("SELECT c.nombre, a.nombre almacen FROM iw_alm_conteo_items i JOIN iw_alm_conteos c ON c.id=i.conteo_id "
                   "LEFT JOIN iw_almacenes a ON a.id=c.almacen_id WHERE i.serie=:s AND c.estado<>'anulado' LIMIT 1", s=serie)
        if dup:
            return {"ok": False, "error": f"La serie {serie} ya está contada ({dup['almacen'] or ''} · {dup['nombre']})"}
    elif cant <= 0:
        return {"ok": False, "error": "Pon la cantidad"}
    with engine.begin() as c:
        iid = int(c.execute(text("INSERT INTO iw_alm_conteo_items (conteo_id, producto_id, serie, cantidad, ubicacion, nota, op) "
                                 "VALUES (:c,:p,:s,:q,:u,:n,:o)"),
                            {"c": cid, "p": pid, "s": serie, "q": cant, "u": _txt(f.get("ubicacion"), 80), "n": _txt(f.get("nota"), 150),
                             "o": _op(request)}).lastrowid)
    t = fila("SELECT SUM(cantidad) total, MAX(creado) ult FROM iw_alm_conteo_items WHERE conteo_id=:c AND producto_id=:p", c=cid, p=pid) or {}
    return {"ok": True, "id": iid, "producto": p["producto"], "serie": serie, "cantidad": cant, "unidad": p["unidad"],
            "total": float(t.get("total") or 0), "ubicacion": _txt(f.get("ubicacion"), 80), "pid": pid,
            "quien": (getattr(request.state, "op", None) or {}).get("nombre") or "",
            "fecha": t["ult"].strftime("%d/%m/%Y %H:%M") if t.get("ult") else ""}


@r.post("/almacen/conteos/{cid:int}/item/{iid:int}/cantidad")
async def conteo_item_cantidad(request: Request, cid: int, iid: int):
    """Corrige la cantidad de una línea ya contada (Julio 28/12). La nota guarda cuánto decía antes y quién la cambió."""
    f = await request.form()
    cant = round(_num(f.get("cantidad")), 2)
    if cant <= 0:
        return {"ok": False, "error": "Pon una cantidad mayor que cero; para quitar la línea usa la papelera"}
    with engine.begin() as c:
        x = c.execute(text("SELECT i.producto_id, i.serie, i.cantidad, k.estado FROM iw_alm_conteo_items i JOIN iw_alm_conteos k ON k.id=i.conteo_id "
                           "WHERE i.id=:i AND i.conteo_id=:c FOR UPDATE"), {"i": iid, "c": cid}).mappings().first()
        if not x:
            return {"ok": False, "error": "Esa línea ya no existe: recarga la página"}
        if x["estado"] != "abierto":
            return {"ok": False, "error": "El conteo ya está cerrado"}
        if x["serie"]:
            return {"ok": False, "error": "Los equipos con serie se cuentan uno por uno"}
        if abs(float(x["cantidad"]) - cant) > 0.001:
            quien = (getattr(request.state, "op", None) or {}).get("nombre") or ""
            nota = f"Antes {_cant(x['cantidad'])} · {quien[:40]} {datetime.now():%d/%m %H:%M}"
            c.execute(text("UPDATE iw_alm_conteo_items SET cantidad=:q, nota=LEFT(CONCAT_WS(' | ', :n, NULLIF(nota,'')),150) WHERE id=:i"),
                      {"q": cant, "n": nota, "i": iid})
    tot = valor("SELECT SUM(cantidad) FROM iw_alm_conteo_items WHERE conteo_id=:c AND producto_id=:p", c=cid, p=x["producto_id"])
    return {"ok": True, "pid": x["producto_id"], "cantidad": _cant(cant), "total": float(tot or 0)}


@r.post("/almacen/conteos/{cid:int}/item/{iid:int}/eliminar")
def conteo_item_eliminar(cid: int, iid: int):
    if (fila("SELECT estado FROM iw_alm_conteos WHERE id=:i", i=cid) or {}).get("estado") != "abierto":
        return {"ok": False, "error": "El conteo ya está cerrado"}
    pid = valor("SELECT producto_id FROM iw_alm_conteo_items WHERE id=:i AND conteo_id=:c", i=iid, c=cid) or 0
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_alm_conteo_items WHERE id=:i AND conteo_id=:c"), {"i": iid, "c": cid})
    tot = valor("SELECT SUM(cantidad) FROM iw_alm_conteo_items WHERE conteo_id=:c AND producto_id=:p", c=cid, p=pid)
    return {"ok": True, "pid": pid, "total": float(tot or 0)}


@r.post("/almacen/conteos/{cid:int}/estado")
async def conteo_estado(request: Request, cid: int):
    f = await request.form()
    nuevo = str(f.get("estado") or "")
    if nuevo not in ("abierto", "cerrado", "anulado"):
        return _ir(f"/almacen/conteos/{cid}", error="Estado no válido")
    tablas_conteo()
    if int(valor("SELECT mov_id FROM iw_alm_conteos WHERE id=:i", i=cid) or 0):
        return _ir(f"/almacen/conteos/{cid}", error="Este conteo ya es el saldo inicial: anula ese movimiento en el Kardex para cambiarlo")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_alm_conteos SET estado=:e, cerrado=IF(:e='abierto',NULL,NOW()), cerrado_por=:o WHERE id=:i"),
                  {"e": nuevo, "o": _op(request), "i": cid})
    return _ir(f"/almacen/conteos/{cid}" if nuevo != "anulado" else "/almacen/conteos",
               ok={"abierto": "Conteo reabierto", "cerrado": "Conteo cerrado", "anulado": "Conteo anulado"}[nuevo])


@r.get("/almacen/conteos/{cid:int}/excel")
def conteo_excel(cid: int):
    import csv
    x = fila("SELECT c.nombre, a.nombre almacen FROM iw_alm_conteos c LEFT JOIN iw_almacenes a ON a.id=c.almacen_id WHERE c.id=:i", i=cid)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Almacén", "Producto", "Serie", "Cantidad", "Ubicación", "Nota", "Contado por", "Fecha"])
    for i in filas("SELECT i.*, p.producto, l.nombre quien FROM iw_alm_conteo_items i JOIN productos p ON p.id=i.producto_id "
                   "LEFT JOIN login l ON l.id=i.op WHERE i.conteo_id=:c ORDER BY p.producto, i.id", c=cid):
        w.writerow([(x or {}).get("almacen") or "", i["producto"], i["serie"], f"{float(i['cantidad']):g}".replace(".", ","), i["ubicacion"],
                    i["nota"], i["quien"] or "", i["creado"].strftime("%d/%m/%Y %H:%M")])
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="conteo_{cid}.csv"'})
