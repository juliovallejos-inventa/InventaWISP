"""Almacén › Kardex: movimientos y stock por almacén (Julio 18/12/2026).

Todo cambio de stock queda como una línea del libro `iw_alm_kardex` (entrada o salida en un almacén). El stock de un
producto en un almacén es la suma de entradas menos salidas, y la tarjeta Kardex es ese mismo libro en orden de fecha.

- Movimientos (`iw_alm_movs`, numerados ING-000001…): ingreso (compra, equipos recuperados), entrega a técnico,
  devolución, traslado, salida/consumo, baja/merma, ajuste y saldo inicial (desde un conteo cerrado).
- Productos por serie: cada equipo en `iw_alm_series` (dónde está y en qué estado: almacén, cliente, baja).
- Productos por metros: se mueven por carrete (`iw_alm_carretes`); el libro guarda los metros de cada carrete.
- Almacén móvil: cada técnico activo tiene su «Móvil – nombre». Lo que se le entrega queda «por recibir» hasta que lo
  confirma desde su celular (Almacén › Mi stock).
- Costo promedio ponderado por producto (`iw_alm_productos.costo_prom`), que se actualiza con cada ingreso con costo.
- Anular un movimiento agrega las líneas contrarias (no borra nada) y devuelve series y carretes a donde estaban.
"""
import json
from datetime import datetime

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from . import inventario as inv
from . import series_uso
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()

#            clave        prefijo  nombre                 icono                 color
TIPOS = {"ingreso": ("ING", "Ingreso", "fa-arrow-down-long", "#00acac"),
         "entrega": ("ENT", "Entrega a técnico", "fa-people-carry-box", "#348fe2"),
         "devolucion": ("DEV", "Devolución", "fa-rotate-left", "#727cb6"),
         "traslado": ("TRA", "Traslado", "fa-right-left", "#49b6d6"),
         "salida": ("SAL", "Salida / consumo", "fa-arrow-up-long", "#f59c1a"),
         "baja": ("BAJ", "Baja / merma", "fa-trash-can", "#ff5b57"),
         "ajuste": ("AJU", "Ajuste", "fa-scale-balanced", "#8753de"),
         "inicial": ("INI", "Saldo inicial", "fa-flag-checkered", "#2d353c")}
AYUDA = {"ingreso": "Lo que entra a un almacén: compras con su guía o factura, o equipos recuperados de clientes. El costo que "
                    "pongas actualiza el costo promedio.",
         "entrega": "Material que sale del almacén al almacén móvil del técnico. Queda «por recibir» hasta que el técnico "
                    "lo confirma desde su celular.",
         "devolucion": "Lo que el técnico devuelve de su almacén móvil al almacén (sobrantes, equipos recuperados).",
         "traslado": "Mover material entre dos almacenes cualquiera (por ejemplo, del principal a un POP).",
         "salida": "Material usado fuera del flujo del técnico: obra, tendido, venta, préstamo. Escribe en qué se usó.",
         "baja": "Material dañado, perdido o robado. Sale del stock con su motivo.",
         "ajuste": "Corrige la cantidad de un producto por cantidad (sobrante o faltante al revisar). Las series se "
                   "corrigen con ingreso o baja, y los metros desde el carrete."}
ESTADOS = {"ok": "Registrado", "por_recibir": "Por recibir", "anulado": "Anulado"}
EST_SERIE = {"almacen": "En almacén", "cliente": "En cliente", "baja": "De baja"}
SALEN = ("entrega", "devolucion", "traslado", "salida", "baja")
PASAN = ("entrega", "devolucion", "traslado")
MENU = "almacen/productos/menu"


@una_vez
def tablas():
    inv.tablas_carretes()
    inv.tablas_conteo()
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_movs (id INT AUTO_INCREMENT PRIMARY KEY, numero VARCHAR(16) NOT NULL DEFAULT '', "
            "tipo VARCHAR(12) NOT NULL, origen_id INT NOT NULL DEFAULT 0, destino_id INT NOT NULL DEFAULT 0, proveedor_id INT NOT NULL DEFAULT 0, "
            "documento VARCHAR(60) NOT NULL DEFAULT '', motivo VARCHAR(20) NOT NULL DEFAULT '', referencia VARCHAR(150) NOT NULL DEFAULT '', "
            "notas TEXT, estado VARCHAR(12) NOT NULL DEFAULT 'ok', conteo_id INT NOT NULL DEFAULT 0, op INT NOT NULL DEFAULT 0, "
            "creado DATETIME DEFAULT CURRENT_TIMESTAMP, recibido_por INT NOT NULL DEFAULT 0, recibido DATETIME NULL, "
            "anulado_por INT NOT NULL DEFAULT 0, anulado DATETIME NULL, anulado_motivo VARCHAR(150) NOT NULL DEFAULT '', "
            "KEY k_t (tipo), KEY k_o (origen_id), KEY k_d (destino_id), KEY k_e (estado)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_kardex (id INT AUTO_INCREMENT PRIMARY KEY, mov_id INT NOT NULL DEFAULT 0, "
            "fecha DATETIME DEFAULT CURRENT_TIMESTAMP, almacen_id INT NOT NULL, producto_id INT NOT NULL, tipo VARCHAR(12) NOT NULL, "
            "entrada DECIMAL(14,2) NOT NULL DEFAULT 0, salida DECIMAL(14,2) NOT NULL DEFAULT 0, costo DECIMAL(12,4) NOT NULL DEFAULT 0, "
            "serie VARCHAR(60) NOT NULL DEFAULT '', carrete_id INT NOT NULL DEFAULT 0, detalle VARCHAR(255) NOT NULL DEFAULT '', "
            "op INT NOT NULL DEFAULT 0, KEY k_ap (almacen_id, producto_id), KEY k_p (producto_id, fecha), KEY k_m (mov_id), KEY k_c (carrete_id)) "
            "DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_alm_series (id INT AUTO_INCREMENT PRIMARY KEY, serie VARCHAR(60) NOT NULL, producto_id INT NOT NULL, "
            "almacen_id INT NOT NULL DEFAULT 0, estado VARCHAR(12) NOT NULL DEFAULT 'almacen', cliente_id INT NOT NULL DEFAULT 0, "
            "mov_id INT NOT NULL DEFAULT 0, prev_mov INT NOT NULL DEFAULT 0, prev_alm INT NULL, prev_est VARCHAR(12) NULL, "
            "actualizado DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, UNIQUE KEY u_s (serie), KEY k_pa (producto_id, almacen_id)) "
            "DEFAULT CHARSET=utf8mb4"))
        c.execute(text("ALTER TABLE iw_alm_productos ADD COLUMN IF NOT EXISTS costo_prom DECIMAL(12,4) NOT NULL DEFAULT 0"))
        c.execute(text("ALTER TABLE iw_alm_movs ADD COLUMN IF NOT EXISTS ref_tipo VARCHAR(10) NOT NULL DEFAULT ''"))
        c.execute(text("ALTER TABLE iw_alm_movs ADD COLUMN IF NOT EXISTS ref_id INT NOT NULL DEFAULT 0"))
        c.execute(text("ALTER TABLE iw_alm_movs ADD COLUMN IF NOT EXISTS cliente_id INT NOT NULL DEFAULT 0"))
        c.execute(text("ALTER TABLE iw_alm_carretes ADD COLUMN IF NOT EXISTS mov_id INT NOT NULL DEFAULT 0"))
        c.execute(text("ALTER TABLE iw_alm_conteos ADD COLUMN IF NOT EXISTS mov_id INT NOT NULL DEFAULT 0"))
        # carretes registrados antes del Kardex: su metraje actual entra como saldo inicial
        c.execute(text(
            "INSERT INTO iw_alm_kardex (almacen_id, producto_id, tipo, entrada, carrete_id, detalle, op, fecha) "
            "SELECT k.almacen_id, k.producto_id, 'inicial', k.metros, k.id, CONCAT('Carrete ', k.etiqueta, ' (registro previo)'), k.creado_por, k.creado "
            "FROM iw_alm_carretes k WHERE k.estado IN ('disponible','en_uso') AND k.metros>0 "
            "AND NOT EXISTS (SELECT 1 FROM iw_alm_kardex x WHERE x.carrete_id=k.id)"))


# ---------------------------------------------------------------- libro (lo usan también los carretes)
def kx(c, almacen_id: int, producto_id: int, tipo: str, cantidad: float, detalle: str = "", op: int = 0, mov_id: int = 0,
       serie: str = "", carrete_id: int = 0, costo: float | None = None) -> None:
    """Una línea del libro: cantidad positiva = entrada, negativa = salida."""
    if abs(cantidad) < 0.0001:
        return
    if costo is None:
        costo = float(c.execute(text("SELECT COALESCE(costo_prom,0) FROM iw_alm_productos WHERE producto_id=:p"), {"p": producto_id}).scalar() or 0)
    c.execute(text("INSERT INTO iw_alm_kardex (mov_id, almacen_id, producto_id, tipo, entrada, salida, costo, serie, carrete_id, detalle, op) "
                   "VALUES (:m,:a,:p,:t,:e,:s,:k,:se,:c,:d,:o)"),
              {"m": mov_id, "a": almacen_id, "p": producto_id, "t": tipo, "e": round(max(cantidad, 0), 2), "s": round(max(-cantidad, 0), 2),
               "k": round(costo or 0, 4), "se": serie, "c": carrete_id, "d": (detalle or "")[:255], "o": op})


def listo() -> bool:
    return bool(valor("SHOW TABLES LIKE 'iw_alm_kardex'"))


def _st(c, aid: int, pid: int) -> float:
    return float(c.execute(text("SELECT COALESCE(SUM(entrada-salida),0) FROM iw_alm_kardex WHERE almacen_id=:a AND producto_id=:p"),
                           {"a": aid, "p": pid}).scalar() or 0)


def stock_total() -> dict[int, float]:
    if not listo():
        return {}
    return {int(x["producto_id"]): float(x["n"] or 0) for x in filas(
        "SELECT producto_id, SUM(entrada-salida) n FROM iw_alm_kardex GROUP BY producto_id")}


def _prods() -> dict[int, dict]:
    return {int(x["id"]): dict(x) for x in filas(
        "SELECT p.id, p.producto, COALESCE(e.control, IF(p.tipo='producto','serie','cantidad')) control, "
        "COALESCE(NULLIF(e.unidad,''), NULLIF(p.medida,''), 'unidades') unidad, COALESCE(e.costo_prom,0) costo_prom, p.costo, "
        "COALESCE(e.categoria,'') categoria, COALESCE(e.stock_min,0) stock_min, COALESCE(e.activo,1) activo, "
        "(SELECT f.id FROM iw_alm_fotos f WHERE f.producto_id=p.id ORDER BY f.principal DESC, f.id LIMIT 1) foto "
        "FROM productos p LEFT JOIN iw_alm_productos e ON e.producto_id=p.id WHERE p.tipo IN ('producto','accesorio')")}


# ---------------------------------------------------------------- bienes a cargo (herramientas, EPP, equipos de medición)
def cats_a_cargo() -> set[str]:
    inv.tablas()
    return {x["nombre"] for x in filas("SELECT nombre FROM iw_alm_categorias WHERE a_cargo=1")}


def _costo(p: dict) -> float:
    for k in ("costo_prom", "costo"):
        try:
            v = float(p.get(k) or 0)
        except (TypeError, ValueError):
            v = 0.0
        if v > 0:
            return v
    return 0.0


def bienes_a_cargo(almacenes: list[int]) -> list[dict]:
    """Lo de categorías «a cargo» que hay hoy en esos almacenes móviles, con su valor."""
    alms = [int(a) for a in almacenes if int(a or 0)]
    cats = cats_a_cargo() if alms and listo() else set()
    if not cats:
        return []
    pr = _prods()
    res = []
    for x in filas("SELECT almacen_id, producto_id, SUM(entrada-salida) n, MAX(IF(entrada>0, fecha, NULL)) desde FROM iw_alm_kardex "
                   f"WHERE almacen_id IN ({','.join(str(a) for a in alms)}) GROUP BY almacen_id, producto_id HAVING n>0.001"):
        p = pr.get(int(x["producto_id"]))
        if not p or p["categoria"] not in cats:
            continue
        n, cu = round(float(x["n"]), 2), _costo(p)
        it = {"almacen_id": int(x["almacen_id"]), "producto_id": int(x["producto_id"]), "producto": p["producto"], "categoria": p["categoria"],
              "unidad": p["unidad"], "control": p["control"], "foto": p.get("foto"), "n": n, "costo": round(cu, 2), "valor": round(n * cu, 2),
              "desde": x["desde"], "series": []}
        if p["control"] == "serie":
            it["series"] = [z["serie"] for z in filas("SELECT serie FROM iw_alm_series WHERE almacen_id=:a AND producto_id=:p AND estado='almacen' "
                                                       "ORDER BY serie", a=it["almacen_id"], p=it["producto_id"])]
        res.append(it)
    res.sort(key=lambda z: (z["categoria"], z["producto"]))
    return res


def a_cargo_de(personal_id: int) -> dict:
    """Bienes a cargo de una persona (sus almacenes móviles): lo que devuelve, o se considera, al liquidarla."""
    alms = [int(x["id"]) for x in filas("SELECT id FROM iw_almacenes WHERE tipo='movil' AND responsable_id=:p", p=int(personal_id or 0))] \
        if listo() else []
    items = bienes_a_cargo(alms)
    return {"items": items, "total": round(sum(x["valor"] for x in items), 2), "n": round(sum(x["n"] for x in items), 2), "almacenes": alms}


def _serie(s) -> str:
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum() or ch in ":-")[:60]


def moviles() -> None:
    """Un almacén móvil por cada técnico activo (y jefe de planta, Julio 20/12) que aún no lo tenga."""
    with engine.begin() as c:
        for p in c.execute(text(
                "SELECT p.id, p.nombre FROM iw_crm_personal p WHERE p.activo=1 AND p.interno=0 AND p.rol IN ('tecnico','lider_cuadrilla','jefe_planta') "
                "AND NOT EXISTS (SELECT 1 FROM iw_almacenes a WHERE a.tipo='movil' AND a.responsable_id=p.id)")).mappings().all():
            nombre = "Móvil – " + " ".join(w.capitalize() for w in str(p["nombre"]).split())
            if c.execute(text("SELECT 1 FROM iw_almacenes WHERE nombre=:n"), {"n": nombre[:100]}).first():
                nombre += f" ({p['id']})"
            c.execute(text("INSERT INTO iw_almacenes (nombre, tipo, responsable_id, notas) VALUES (:n,'movil',:r,'Creado solo para el Kardex')"),
                      {"n": nombre[:100], "r": p["id"]})


def _almacenes() -> list[dict]:
    return [dict(x) for x in filas("SELECT a.id, a.nombre, a.tipo, a.responsable_id, p.operador_id FROM iw_almacenes a "
                                   "LEFT JOIN iw_crm_personal p ON p.id=a.responsable_id WHERE a.activo=1 "
                                   "ORDER BY a.tipo='movil', FIELD(a.tipo,'principal','zona','cuadrilla','movil'), a.nombre")]


def _puede(request, permiso: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(getattr(request.state, "op", None), permiso)


def _mis_moviles(request) -> list[int]:
    lid = inv._op(request)
    return [int(x["id"]) for x in filas("SELECT a.id FROM iw_almacenes a JOIN iw_crm_personal p ON p.id=a.responsable_id "
                                        "WHERE a.tipo='movil' AND p.operador_id=:o", o=lid)] if lid else []


def pendientes_login(lid: int) -> int:
    """Entregas por confirmar del técnico (para el aviso en su agenda)."""
    if not lid or not listo():
        return 0
    return int(valor("SELECT COUNT(*) FROM iw_alm_movs m JOIN iw_almacenes a ON a.id=m.destino_id JOIN iw_crm_personal p ON p.id=a.responsable_id "
                     "WHERE m.estado='por_recibir' AND p.operador_id=:o", o=lid) or 0)


# ---------------------------------------------------------------- stock
@r.get("/almacen/kardex")
def stock(request: Request, alm: int = 0, cat: str = "", ver: str = "con"):
    tablas()
    moviles()
    pr = _prods()
    cond, p = "", {}
    if alm:
        cond, p = "WHERE k.almacen_id=:a", {"a": alm}
    por = {}
    for x in filas(f"SELECT k.producto_id, k.almacen_id, SUM(k.entrada-k.salida) n FROM iw_alm_kardex k {cond} "
                   "GROUP BY k.producto_id, k.almacen_id HAVING ABS(n)>0.001", **p):
        por.setdefault(int(x["producto_id"]), []).append((int(x["almacen_id"]), float(x["n"])))
    alms = {a["id"]: a for a in _almacenes()}
    lista = []
    for pid, d in pr.items():
        if not d["activo"] and pid not in por:
            continue
        if cat and (d["categoria"] or "Sin categoría") != cat:
            continue
        reparto = sorted(por.get(pid, []), key=lambda z: (alms.get(z[0], {}).get("tipo") == "movil", -z[1]))
        total = round(sum(n for _, n in reparto), 2)
        if ver == "con" and not reparto:
            continue
        lista.append({**d, "total": total, "valor": round(total * float(d["costo_prom"] or 0), 2),
                      "bajo": float(d["stock_min"] or 0) > 0 and total < float(d["stock_min"]),
                      "reparto": [{"id": a, "nombre": alms.get(a, {}).get("nombre", "Sin almacén"), "n": n,
                                   "movil": alms.get(a, {}).get("tipo") == "movil"} for a, n in reparto]})
    lista.sort(key=lambda z: (z["categoria"] or "zz", z["producto"]))
    return inv._pagina(request, "alm_kardex.html", paso="kardex", titulo="Kardex y stock", tab="stock", lista=lista, alms=list(alms.values()),
                       alm=alm, cat=cat, ver=ver, cats=inv._categorias(), tipos=TIPOS, valor_total=round(sum(z["valor"] for z in lista), 2),
                       sin_costo=_con_precio_sin_costo() if _puede(request, "almacen/productos/editar") else [],
                       pendientes=int(valor("SELECT COUNT(*) FROM iw_alm_movs WHERE estado='por_recibir'") or 0))


@r.get("/almacen/kardex/movimientos")
def movimientos(request: Request, tipo: str = "", alm: int = 0, estado: str = ""):
    tablas()
    cond, p = ["1=1"], {}
    if tipo in TIPOS:
        cond.append("m.tipo=:t"); p["t"] = tipo
    if alm:
        cond.append("(m.origen_id=:a OR m.destino_id=:a)"); p["a"] = alm
    if estado in ESTADOS:
        cond.append("m.estado=:e"); p["e"] = estado
    lista = [dict(x) for x in filas(
        "SELECT m.*, o.nombre origen, d.nombre destino, l.nombre quien, pv.proveedor, "
        "(SELECT COUNT(DISTINCT k.producto_id) FROM iw_alm_kardex k WHERE k.mov_id=m.id AND k.tipo<>'anulacion') productos "
        "FROM iw_alm_movs m LEFT JOIN iw_almacenes o ON o.id=m.origen_id LEFT JOIN iw_almacenes d ON d.id=m.destino_id "
        "LEFT JOIN login l ON l.id=m.op LEFT JOIN proveedores pv ON pv.id=m.proveedor_id "
        f"WHERE {' AND '.join(cond)} ORDER BY m.creado DESC, m.id DESC LIMIT 500", **p)]
    return inv._pagina(request, "alm_kardex.html", paso="kardex", titulo="Movimientos", tab="movs", movs=lista, alms=_almacenes(),
                       tipo=tipo, alm=alm, estado=estado, tipos=TIPOS, estados=ESTADOS)


@r.get("/almacen/kardex/producto/{pid:int}")
def tarjeta(request: Request, pid: int, alm: int = 0):
    """Tarjeta Kardex de un producto: entradas, salidas y saldo, de todos los almacenes o de uno."""
    tablas()
    d = _prods().get(pid)
    if not d:
        return inv._ir("/almacen/kardex", error="Ese producto no existe")
    cond, p = "k.producto_id=:p", {"p": pid}
    if alm:
        cond += " AND k.almacen_id=:a"; p["a"] = alm
    lineas = [dict(x) for x in filas(
        "SELECT k.*, m.numero, m.tipo mtipo, m.estado mestado, a.nombre almacen, l.nombre quien, c.etiqueta FROM iw_alm_kardex k "
        "LEFT JOIN iw_alm_movs m ON m.id=k.mov_id LEFT JOIN iw_almacenes a ON a.id=k.almacen_id LEFT JOIN login l ON l.id=k.op "
        f"LEFT JOIN iw_alm_carretes c ON c.id=k.carrete_id WHERE {cond} ORDER BY k.fecha, k.id", **p)]
    saldo = 0.0
    for x in lineas:
        saldo = round(saldo + float(x["entrada"]) - float(x["salida"]), 2)
        x["saldo"] = saldo
    lineas.reverse()
    series = filas("SELECT s.*, a.nombre almacen FROM iw_alm_series s LEFT JOIN iw_almacenes a ON a.id=s.almacen_id "
                   "WHERE s.producto_id=:p" + (" AND s.almacen_id=:a" if alm else "") + " ORDER BY s.estado, a.nombre, s.serie", **p) \
        if d["control"] == "serie" else []
    car = filas("SELECT c.*, a.nombre almacen FROM iw_alm_carretes c LEFT JOIN iw_almacenes a ON a.id=c.almacen_id WHERE c.producto_id=:p "
                "AND c.estado IN ('disponible','en_uso')" + (" AND c.almacen_id=:a" if alm else "") + " ORDER BY c.etiqueta", **p) \
        if d["control"] == "metros" else []
    return inv._pagina(request, "alm_kardex_prod.html", paso="kardex", titulo=f"Kardex · {d['producto']}", d=d, pid=pid, alm=alm,
                       alms=_almacenes(), lineas=lineas[:1000], saldo=saldo, series=series, car=car, tipos=TIPOS, est_serie=EST_SERIE,
                       traza=_puede(request, "almacen/productos/editar"))


# ---------------------------------------------------------------- registrar un movimiento
@r.get("/almacen/kardex/nuevo")
def nuevo(request: Request, tipo: str = "entrega", origen: int = 0, destino: int = 0):
    tablas()
    moviles()
    tipo = tipo if tipo in TIPOS and tipo != "inicial" else "entrega"
    alms = _almacenes()
    fijos = [a for a in alms if a["tipo"] != "movil"]
    movs = [a for a in alms if a["tipo"] == "movil"]
    al_o = {"entrega": fijos, "devolucion": movs}.get(tipo, alms)
    al_d = {"entrega": movs, "devolucion": fijos}.get(tipo, alms)
    provs = filas("SELECT id, proveedor FROM proveedores ORDER BY proveedor")
    return inv._pagina(request, "alm_kardex_nuevo.html", paso="kardex", titulo="Nuevo movimiento", tipo=tipo, tipos=TIPOS, ayuda=AYUDA.get(tipo, ""),
                       al_o=al_o, al_d=al_d, origen=origen, destino=destino, provs=provs,
                       prods=[p for p in inv._prod_cat()], sale=tipo in SALEN, pasa=tipo in PASAN)


@r.get("/almacen/kardex/disponible.json")
def disponible(alm: int, pid: int):
    """Lo que hay de un producto en un almacén (para elegir series y carretes al registrar una salida)."""
    tablas()
    return {"cant": round(float(valor("SELECT COALESCE(SUM(entrada-salida),0) FROM iw_alm_kardex WHERE almacen_id=:a AND producto_id=:p",
                                      a=alm, p=pid) or 0), 2),
            "series": [x["serie"] for x in filas("SELECT serie FROM iw_alm_series WHERE producto_id=:p AND almacen_id=:a AND estado='almacen' "
                                                 "ORDER BY serie", p=pid, a=alm)],
            "carretes": [{"id": int(x["id"]), "etiqueta": x["etiqueta"], "metros": float(x["metros"]), "retazo": int(x["es_retazo"])}
                         for x in filas("SELECT id, etiqueta, metros, es_retazo FROM iw_alm_carretes WHERE producto_id=:p AND almacen_id=:a "
                                        "AND estado IN ('disponible','en_uso') AND metros>0 ORDER BY es_retazo, etiqueta", p=pid, a=alm)]}


class Error(Exception):
    pass


def _nombre_alm(c, aid: int) -> str:
    return str(c.execute(text("SELECT nombre FROM iw_almacenes WHERE id=:i"), {"i": aid}).scalar() or "sin almacén")


def _mover_serie(c, s: dict | None, serie: str, pid: int, alm: int, estado: str, mid: int, cliente: int = 0) -> None:
    if s:
        c.execute(text("UPDATE iw_alm_series SET prev_mov=mov_id, prev_alm=almacen_id, prev_est=estado, almacen_id=:a, estado=:e, "
                       "cliente_id=:cl, mov_id=:m WHERE id=:i"), {"a": alm, "e": estado, "cl": cliente, "m": mid, "i": s["id"]})
    else:
        c.execute(text("INSERT INTO iw_alm_series (serie, producto_id, almacen_id, estado, mov_id) VALUES (:s,:p,:a,:e,:m)"),
                  {"s": serie, "p": pid, "a": alm, "e": estado, "m": mid})


def _numerar(c, mid: int, tipo: str) -> str:
    """Correlativo por tipo (ING-000001, ENT-000001…), sin huecos por intentos fallidos."""
    n = int(c.execute(text("SELECT COALESCE(MAX(CAST(SUBSTRING(numero,5) AS UNSIGNED)),0)+1 FROM iw_alm_movs WHERE tipo=:t AND id<>:i FOR UPDATE"),
                      {"t": tipo, "i": mid}).scalar() or 1)
    numero = f"{TIPOS[tipo][0]}-{n:06d}"
    c.execute(text("UPDATE iw_alm_movs SET numero=:n WHERE id=:i"), {"n": numero, "i": mid})
    return numero


def _recalc_serie(c, serie: str) -> None:
    """Dónde está una serie según su historia vigente en el libro (sin movimientos anulados)."""
    estado = None
    for k in c.execute(text("SELECT k.almacen_id, k.entrada, k.mov_id, m.tipo FROM iw_alm_kardex k LEFT JOIN iw_alm_movs m ON m.id=k.mov_id "
                            "WHERE k.serie=:s AND k.tipo<>'anulacion' AND COALESCE(m.estado,'ok')<>'anulado' ORDER BY k.id"), {"s": serie}).mappings().all():
        if float(k["entrada"]) > 0:
            estado = (int(k["almacen_id"]), "almacen", int(k["mov_id"]))
        else:
            estado = (int(k["almacen_id"]), {"salida": "cliente", "baja": "baja"}.get(k["tipo"], "almacen"), int(k["mov_id"]))
    if estado is None:
        c.execute(text("DELETE FROM iw_alm_series WHERE serie=:s"), {"s": serie})
    else:
        c.execute(text("UPDATE iw_alm_series SET almacen_id=:a, estado=:e, mov_id=:m WHERE serie=:s"),
                  {"a": estado[0], "e": estado[1], "m": estado[2], "s": serie})


def registrar(c, tipo: str, cab: dict, lineas: list[dict], op: int) -> tuple[int, str]:
    """Valida y aplica un movimiento completo dentro de la transacción `c`. Lanza Error con un mensaje claro."""
    pr = _prods()
    o, d = int(cab.get("origen") or 0), int(cab.get("destino") or 0)
    if tipo in SALEN and not o:
        raise Error("Elige el almacén de origen")
    if tipo in PASAN + ("ingreso", "ajuste", "inicial") and not d:
        raise Error("Elige el almacén de destino" if tipo != "ajuste" else "Elige el almacén")
    if tipo in PASAN and o == d:
        raise Error("El origen y el destino son el mismo almacén")
    if tipo in ("salida", "baja", "ajuste") and not cab.get("referencia"):
        raise Error({"salida": "Escribe en qué se usó (cliente, orden, obra…)", "baja": "Escribe el motivo de la baja",
                     "ajuste": "Escribe el motivo del ajuste"}[tipo])
    if not lineas:
        raise Error("Agrega al menos un producto")
    d_movil = bool(d) and c.execute(text("SELECT tipo FROM iw_almacenes WHERE id=:i"), {"i": d}).scalar() == "movil"
    estado = "por_recibir" if tipo in PASAN and d_movil else "ok"
    mid = int(c.execute(text(
        "INSERT INTO iw_alm_movs (tipo, origen_id, destino_id, proveedor_id, documento, motivo, referencia, notas, estado, conteo_id, op) "
        "VALUES (:t,:o,:d,:pv,:doc,:mot,:ref,:n,:e,:cn,:op)"),
        {"t": tipo, "o": o if tipo in SALEN else 0, "d": d if tipo not in ("salida", "baja") else 0, "pv": int(cab.get("proveedor") or 0),
         "doc": inv._txt(cab.get("documento"), 60), "mot": inv._txt(cab.get("motivo"), 20), "ref": inv._txt(cab.get("referencia"), 150),
         "n": str(cab.get("notas") or "").strip()[:2000], "e": estado, "cn": int(cab.get("conteo") or 0), "op": op}).lastrowid)
    if cab.get("ref_tipo"):
        c.execute(text("UPDATE iw_alm_movs SET ref_tipo=:t, ref_id=:i, cliente_id=:c WHERE id=:m"),
                  {"t": cab["ref_tipo"], "i": int(cab.get("ref_id") or 0), "c": int(cab.get("cliente") or 0), "m": mid})
    numero = _numerar(c, mid, tipo)
    ref = inv._txt(cab.get("referencia"), 120)
    det = {"ingreso": inv._txt(cab.get("documento"), 60) or "Ingreso", "salida": ref, "baja": ref, "ajuste": ref}.get(tipo, "")
    n_o, n_d = (_nombre_alm(c, o) if o else ""), (_nombre_alm(c, d) if d else "")
    uso = series_uso.en_uso()[0] if tipo in ("entrega", "traslado") and any(ln.get("series") for ln in lineas) else {}
    for ln in lineas:
        pid = int(ln.get("pid") or 0)
        p = pr.get(pid)
        if not p:
            raise Error("Hay un producto que ya no existe en el catálogo")
        nom, ctl = p["producto"], p["control"]
        if ctl == "cantidad":
            q = round(inv._num(ln.get("cant")), 2)
            if tipo == "ajuste":
                if abs(q) < 0.001:
                    raise Error(f"{nom}: pon cuánto sumar o restar")
                if q < 0 and _st(c, d, pid) + q < -0.001:
                    raise Error(f"{nom}: en {n_d} solo hay {_st(c, d, pid):g}; no se puede restar {-q:g}")
                kx(c, d, pid, "ajuste", q, det, op, mid)
                continue
            if q <= 0:
                raise Error(f"{nom}: pon la cantidad")
            if tipo in SALEN:
                hay = _st(c, o, pid)
                if q > hay + 0.001:
                    raise Error(f"{nom}: en {n_o} solo hay {hay:g} {p['unidad']}")
                kx(c, o, pid, tipo, -q, det or f"A {n_d}", op, mid)
            if tipo == "ingreso":
                costo = round(inv._num(ln.get("costo")), 4)
                _costo_prom(c, pid, q, costo)
                kx(c, d, pid, tipo, q, det, op, mid, costo=costo or None)
            elif tipo in PASAN:
                kx(c, d, pid, tipo, q, f"De {n_o}", op, mid)
        elif ctl == "serie":
            series = list(dict.fromkeys(_serie(s) for s in (ln.get("series") or []) if _serie(s)))
            if not series:
                raise Error(f"{nom}: escanea o escribe al menos una serie")
            if tipo == "ajuste":
                raise Error(f"{nom}: las series se corrigen con un ingreso o una baja, no con ajuste")
            costo = round(inv._num(ln.get("costo")), 4)
            if tipo == "ingreso" and costo:
                _costo_prom(c, pid, len(series), costo)
            for s in series:
                x = c.execute(text("SELECT * FROM iw_alm_series WHERE serie=:s FOR UPDATE"), {"s": s}).mappings().first()
                if tipo == "ingreso":
                    if x and x["estado"] == "almacen":
                        raise Error(f"La serie {s} ya está en {_nombre_alm(c, x['almacen_id'])}")
                    if x and int(x["producto_id"]) != pid:
                        raise Error(f"La serie {s} está registrada como otro producto")
                    _mover_serie(c, x, s, pid, d, "almacen", mid)
                    kx(c, d, pid, tipo, 1, det + (" · recuperada" if x else ""), op, mid, serie=s, costo=costo or None)
                    continue
                if not x or x["estado"] != "almacen" or int(x["almacen_id"]) != o or int(x["producto_id"]) != pid:
                    donde = ("no está registrada" if not x else f"está en {_nombre_alm(c, x['almacen_id'])}" if x["estado"] == "almacen"
                             else EST_SERIE.get(x["estado"], x["estado"]).lower())
                    raise Error(f"La serie {s} no está en {n_o} ({donde})")
                if tipo in ("entrega", "traslado"):
                    u = uso.get(series_uso.clave(s))
                    if u and series_uso.es_segura(u):
                        raise Error(f"La serie {s} ya está instalada en {u['nombre']} (cliente Nº {u['cliente_id']}): no se puede entregar. "
                                    "Si la tienes en la mano, corrige primero la ONU del servicio de ese cliente")
                kx(c, o, pid, tipo, -1, det or f"A {n_d}", op, mid, serie=s)
                if tipo in PASAN:
                    _mover_serie(c, x, s, pid, d, "almacen", mid)
                    kx(c, d, pid, tipo, 1, f"De {n_o}", op, mid, serie=s)
                else:
                    _mover_serie(c, x, s, pid, o, "cliente" if tipo == "salida" else "baja", mid, int(cab.get("cliente") or 0))
        else:  # metros: por carrete
            if tipo == "ajuste":
                raise Error(f"{nom}: los metros se corrigen desde el carrete (Catálogo › Carretes)")
            if tipo == "ingreso":
                nuevos = [z for z in (ln.get("nuevos") or []) if inv._num(z.get("m")) > 0]
                if not nuevos:
                    raise Error(f"{nom}: pon los metros de cada carrete")
                costo = round(inv._num(ln.get("costo")), 4)  # costo por metro
                if costo:
                    _costo_prom(c, pid, sum(round(inv._num(z.get("m")), 2) for z in nuevos), costo)
                for z in nuevos:
                    m = round(inv._num(z.get("m")), 2)
                    et = inv._txt(z.get("et"), 40).upper() or inv._sugerir_etiqueta(pid)
                    if c.execute(text("SELECT 1 FROM iw_alm_carretes WHERE etiqueta=:e"), {"e": et}).first():
                        raise Error(f"La etiqueta {et} ya existe")
                    kid = int(c.execute(text(
                        "INSERT INTO iw_alm_carretes (etiqueta, producto_id, almacen_id, metros_ini, metros, marca_ini, mov_id, creado_por) "
                        "VALUES (:e,:p,:a,:m,:m,:ki,:mv,:o)"),
                        {"e": et, "p": pid, "a": d, "m": m, "ki": round(inv._num(z.get("marca")), 2) if str(z.get("marca") or "").strip() else None,
                         "mv": mid, "o": op}).lastrowid)
                    inv._mov(c, kid, "alta", m, m, f"Ingreso {numero}" + (f" · {det}" if det != "Ingreso" else ""), op)
                    kx(c, d, pid, tipo, m, det, op, mid, carrete_id=kid, costo=costo or None)
            elif tipo in PASAN:
                ids = list(dict.fromkeys(int(i) for i in (ln.get("car_ids") or []) if int(i or 0)))
                if not ids:
                    raise Error(f"{nom}: marca los carretes que se mueven")
                for kid in ids:
                    k = c.execute(text("SELECT * FROM iw_alm_carretes WHERE id=:i FOR UPDATE"), {"i": kid}).mappings().first()
                    if not k or int(k["almacen_id"]) != o or k["estado"] not in ("disponible", "en_uso") or int(k["producto_id"]) != pid:
                        raise Error(f"El carrete {k['etiqueta'] if k else kid} no está disponible en {n_o}")
                    m = float(k["metros"])
                    c.execute(text("UPDATE iw_alm_carretes SET almacen_id=:a WHERE id=:i"), {"a": d, "i": kid})
                    inv._mov(c, kid, "traslado", 0, m, f"{numero}: de {n_o} a {n_d}", op)
                    kx(c, o, pid, tipo, -m, f"A {n_d}", op, mid, carrete_id=kid)
                    kx(c, d, pid, tipo, m, f"De {n_o}", op, mid, carrete_id=kid)
            else:  # salida / baja de metros de un carrete
                usos = [z for z in (ln.get("usos") or []) if inv._num(z.get("m")) > 0]
                if not usos:
                    raise Error(f"{nom}: elige el carrete y los metros")
                for z in usos:
                    kid, m = int(z.get("id") or 0), round(inv._num(z.get("m")), 2)
                    k = c.execute(text("SELECT * FROM iw_alm_carretes WHERE id=:i FOR UPDATE"), {"i": kid}).mappings().first()
                    if not k or int(k["almacen_id"]) != o or k["estado"] not in ("disponible", "en_uso"):
                        raise Error(f"Ese carrete no está disponible en {n_o}")
                    if m > float(k["metros"]) + 0.001:
                        raise Error(f"El carrete {k['etiqueta']} solo tiene {float(k['metros']):g} m")
                    saldo = round(float(k["metros"]) - m, 2)
                    c.execute(text("UPDATE iw_alm_carretes SET metros=:s, estado=IF(:s<=0,'agotado',IF(estado='disponible','en_uso',estado)) "
                                   "WHERE id=:i"), {"s": saldo, "i": kid})
                    inv._mov(c, kid, "consumo" if tipo == "salida" else "ajuste", -m, saldo, f"{numero}: {det}", op)
                    kx(c, o, pid, tipo, -m, det, op, mid, carrete_id=kid)
    return mid, numero


def _costo_prom(c, pid: int, q: float, costo: float) -> None:
    if costo <= 0 or q <= 0:
        return
    tot = float(c.execute(text("SELECT COALESCE(SUM(entrada-salida),0) FROM iw_alm_kardex WHERE producto_id=:p"), {"p": pid}).scalar() or 0)
    prom = float(c.execute(text("SELECT COALESCE(costo_prom,0) FROM iw_alm_productos WHERE producto_id=:p"), {"p": pid}).scalar() or 0)
    nuevo = costo if tot <= 0 or prom <= 0 else (tot * prom + q * costo) / (tot + q)
    c.execute(text("INSERT INTO iw_alm_productos (producto_id, control, costo_prom) VALUES (:p, 'cantidad', :k) "
                   "ON DUPLICATE KEY UPDATE costo_prom=:k"), {"p": pid, "k": round(nuevo, 4)})


def precio_referencial(c, pid: int, costo: float, antes: float = 0) -> bool:
    """El precio del catálogo valoriza el stock y los movimientos (Julio 30/12/2026) mientras ningún Ingreso traiga su propio costo.
    Desde que hay un costo de compra manda el promedio y aquí no se toca nada. `antes`: el precio que tenía, para poder corregirlo."""
    if costo <= 0:
        return False
    prom = float(c.execute(text("SELECT COALESCE(costo_prom,0) FROM iw_alm_productos WHERE producto_id=:p FOR UPDATE"), {"p": pid}).scalar() or 0)
    if prom and abs(prom - antes) > 0.005:
        return False
    if c.execute(text("SELECT 1 FROM iw_alm_kardex WHERE producto_id=:p AND costo>0 AND ABS(costo-:k)>0.005 LIMIT 1"), {"p": pid, "k": prom}).first():
        return False
    c.execute(text("UPDATE iw_alm_productos SET costo_prom=:k WHERE producto_id=:p"), {"k": round(costo, 4), "p": pid})
    c.execute(text("UPDATE iw_alm_kardex SET costo=:k WHERE producto_id=:p"), {"k": round(costo, 4), "p": pid})
    return True


def _con_precio_sin_costo() -> list[dict]:
    """Productos con precio en el catálogo cuyo stock sigue en S/ 0.00 porque el precio se puso después de registrarlos."""
    return filas("SELECT p.id, p.producto, p.costo FROM productos p JOIN iw_alm_productos e ON e.producto_id=p.id WHERE p.costo>0 AND e.costo_prom=0 "
                 "AND EXISTS (SELECT 1 FROM iw_alm_kardex k WHERE k.producto_id=p.id) ORDER BY p.producto")


@r.post("/almacen/kardex/costos")
def costos_aplicar(request: Request):
    tablas()
    with engine.begin() as c:
        n = sum(precio_referencial(c, int(x["id"]), float(x["costo"])) for x in _con_precio_sin_costo())
    return inv._ir("/almacen/kardex", ok=f"Precio aplicado a {n} producto{'s' if n != 1 else ''}. Las cantidades no cambiaron")


@r.post("/almacen/kardex/nuevo")
async def nuevo_guardar(request: Request):
    tablas()
    try:
        datos = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "Datos no válidos"})
    tipo = str(datos.get("tipo") or "")
    if tipo not in TIPOS or tipo == "inicial":
        return {"ok": False, "error": "Tipo de movimiento no válido"}
    try:
        with engine.begin() as c:
            mid, numero = registrar(c, tipo, datos, list(datos.get("lineas") or []), inv._op(request))
    except Error as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "url": f"/almacen/kardex/mov/{mid}?ok=" + f"{numero} registrado"}


# ---------------------------------------------------------------- ver, recibir y anular
def _mov_ver(mid: int):
    return fila("SELECT m.*, o.nombre origen, o.tipo otipo, d.nombre destino, d.tipo dtipo, pd.operador_id dest_login, po.operador_id orig_login, "
                "pd.nombre dest_resp, l.nombre quien, lr.nombre recibio, la.nombre anulo, pv.proveedor, cn.nombre conteo "
                "FROM iw_alm_movs m LEFT JOIN iw_almacenes o ON o.id=m.origen_id LEFT JOIN iw_almacenes d ON d.id=m.destino_id "
                "LEFT JOIN iw_crm_personal pd ON pd.id=d.responsable_id LEFT JOIN iw_crm_personal po ON po.id=o.responsable_id "
                "LEFT JOIN login l ON l.id=m.op LEFT JOIN login lr ON lr.id=m.recibido_por LEFT JOIN login la ON la.id=m.anulado_por "
                "LEFT JOIN proveedores pv ON pv.id=m.proveedor_id LEFT JOIN iw_alm_conteos cn ON cn.id=m.conteo_id WHERE m.id=:i", i=mid)


@r.get("/almacen/kardex/mov/{mid:int}")
def mov_ver(request: Request, mid: int):
    tablas()
    m = _mov_ver(mid)
    lid = inv._op(request)
    if not m:
        return inv._ir("/almacen/kardex/movimientos", error="Ese movimiento no existe")
    gestor = _puede(request, MENU)
    if not gestor and lid not in (m["dest_login"], m["orig_login"]):
        return inv._ir("/almacen/mi-stock", error="Ese vale no es tuyo")
    pr = _prods()
    # una fila por producto: lo que se movió (del lado del destino, o del origen si es salida/baja/ajuste)
    res: dict[int, dict] = {}
    for k in filas("SELECT k.*, c.etiqueta FROM iw_alm_kardex k LEFT JOIN iw_alm_carretes c ON c.id=k.carrete_id "
                   "WHERE k.mov_id=:m AND k.tipo<>'anulacion' ORDER BY k.id", m=mid):
        lado = m["destino_id"] if m["tipo"] in PASAN + ("ingreso",) else None
        if lado is not None and int(k["almacen_id"]) != int(lado):
            continue
        p = pr.get(int(k["producto_id"]), {"producto": "?", "unidad": "", "control": "cantidad"})
        x = res.setdefault(int(k["producto_id"]), {"producto": p["producto"], "unidad": p["unidad"], "control": p["control"], "foto": p.get("foto"),
                                                    "cant": 0.0, "costo": 0.0, "series": [], "carretes": [], "instaladas": []})
        q = float(k["entrada"]) - float(k["salida"])
        if m["tipo"] == "inicial" and k["tipo"] == "salida":  # contada pero ya instalada: no suma al stock
            x["cant"], x["costo"] = round(x["cant"] - abs(q), 2), round(x["costo"] - abs(q) * float(k["costo"] or 0), 2)
            x["series"].remove(k["serie"])
            x["instaladas"].append(k["serie"])
            continue
        x["cant"] = round(x["cant"] + (q if m["tipo"] == "ajuste" else abs(q)), 2)
        x["costo"] = round(x["costo"] + abs(q) * float(k["costo"] or 0), 2)
        if k["serie"]:
            x["series"].append(k["serie"])
        if k["carrete_id"]:
            x["carretes"].append(f"{k['etiqueta'] or k['carrete_id']} ({abs(q):g} m)")
    puede_recibir = m["estado"] == "por_recibir" and (lid == m["dest_login"] or _puede(request, "almacen/productos/editar"))
    return inv._pagina(request, "alm_kardex_mov.html", paso="kardex", titulo=m["numero"], m=m,
                       trabajo=f"/almacen/trabajos?ver={m['ref_tipo']}-{m['ref_id']}" if m["ref_tipo"] in ("venta", "orden") and _puede(request, "almacen/trabajos/menu") else "",
                       instaladas=bool(gestor and m["tipo"] == "inicial" and m["conteo_id"] and m["estado"] != "anulado"),
                       items=list(res.values()), tipos=TIPOS,
                       estados=ESTADOS, gestor=gestor, puede_recibir=puede_recibir, puede_anular=gestor and m["estado"] != "anulado"
                       and _puede(request, "almacen/productos/eliminar"), total=round(sum(x["costo"] for x in res.values()), 2))


@r.post("/almacen/kardex/mov/{mid:int}/recibir")
def recibir(request: Request, mid: int):
    m = _mov_ver(mid)
    lid = inv._op(request)
    if not m or m["estado"] != "por_recibir":
        return inv._ir(f"/almacen/kardex/mov/{mid}", error="Este vale no está pendiente")
    if lid != m["dest_login"] and not _puede(request, "almacen/productos/editar"):
        return inv._ir("/almacen/mi-stock", error="Solo el técnico que recibe puede confirmarlo")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_alm_movs SET estado='ok', recibido_por=:o, recibido=NOW() WHERE id=:i AND estado='por_recibir'"), {"o": lid, "i": mid})
    return inv._ir("/almacen/mi-stock" if lid == m["dest_login"] else f"/almacen/kardex/mov/{mid}", ok=f"{m['numero']}: recepción confirmada")


@r.post("/almacen/kardex/mov/{mid:int}/anular")
async def anular(request: Request, mid: int):
    f = await request.form()
    motivo = inv._txt(f.get("motivo"), 150)
    op = inv._op(request)
    volver = f"/almacen/kardex/mov/{mid}"
    if not motivo:
        return inv._ir(volver, error="Escribe por qué se anula")
    try:
        with engine.begin() as c:
            m = c.execute(text("SELECT * FROM iw_alm_movs WHERE id=:i FOR UPDATE"), {"i": mid}).mappings().first()
            if not m or m["estado"] == "anulado":
                raise Error("Ya está anulado")
            _anular(c, m, op, motivo)
    except Error as e:
        return inv._ir(volver, error=str(e))
    return inv._ir(volver, ok=f"{m['numero']} anulado: el stock volvió a como estaba")


def _anular(c, m, op: int, motivo: str) -> None:
    mid, numero = int(m["id"]), m["numero"]
    rows = [dict(x) for x in c.execute(text("SELECT * FROM iw_alm_kardex WHERE mov_id=:m AND tipo<>'anulacion'"), {"m": mid}).mappings().all()]
    # 1) se puede deshacer: series y carretes siguen donde los dejó este movimiento
    for s in {x["serie"] for x in rows if x["serie"]}:
        ser = c.execute(text("SELECT * FROM iw_alm_series WHERE serie=:s FOR UPDATE"), {"s": s}).mappings().first()
        if not ser or int(ser["mov_id"]) != mid:
            raise Error(f"La serie {s} tuvo movimientos después: anula primero esos")
    for kid in {int(x["carrete_id"]) for x in rows if x["carrete_id"]}:
        k = c.execute(text("SELECT * FROM iw_alm_carretes WHERE id=:i FOR UPDATE"), {"i": kid}).mappings().first()
        if not k:
            continue
        if int(k["mov_id"]) == mid and (abs(float(k["metros"]) - float(k["metros_ini"])) > 0.001 or
                                        c.execute(text("SELECT 1 FROM iw_alm_carretes WHERE origen_id=:i"), {"i": kid}).first()):
            raise Error(f"El carrete {k['etiqueta']} ya se usó: descarga o anula sus consumos primero")
        if m["tipo"] in PASAN and int(k["almacen_id"]) != int(m["destino_id"]):
            raise Error(f"El carrete {k['etiqueta']} ya no está en el almacén de destino")
    for (a, p), q in _suma(rows, lambda x: not x["serie"] and not x["carrete_id"]).items():
        if q > 0.001 and _st(c, a, p) - q < -0.001:
            nom = c.execute(text("SELECT producto FROM productos WHERE id=:i"), {"i": p}).scalar()
            raise Error(f"{nom}: ya se usó parte de lo que entró en {_nombre_alm(c, a)}; no alcanza para anular")
    # 2) líneas contrarias en el libro
    for x in rows:
        kx(c, int(x["almacen_id"]), int(x["producto_id"]), "anulacion", float(x["salida"]) - float(x["entrada"]), f"Anula {numero}: {motivo}",
           op, mid, serie=x["serie"], carrete_id=int(x["carrete_id"]), costo=float(x["costo"]))
    c.execute(text("UPDATE iw_alm_movs SET estado='anulado', anulado_por=:o, anulado=NOW(), anulado_motivo=:mo WHERE id=:i"),
              {"o": op, "mo": motivo, "i": mid})
    # 3) series a donde estaban antes (o fuera, si entraron con este movimiento)
    for s in {x["serie"] for x in rows if x["serie"]}:
        _recalc_serie(c, s)
    # 4) carretes
    for kid in {int(x["carrete_id"]) for x in rows if x["carrete_id"]}:
        k = c.execute(text("SELECT * FROM iw_alm_carretes WHERE id=:i"), {"i": kid}).mappings().first()
        if not k:
            continue
        if int(k["mov_id"]) == mid:
            c.execute(text("DELETE FROM iw_alm_carrete_mov WHERE carrete_id=:i"), {"i": kid})
            c.execute(text("DELETE FROM iw_alm_carretes WHERE id=:i"), {"i": kid})
        elif m["tipo"] in PASAN:
            c.execute(text("UPDATE iw_alm_carretes SET almacen_id=:a WHERE id=:i"), {"a": m["origen_id"], "i": kid})
            inv._mov(c, kid, "traslado", 0, float(k["metros"]), f"Anulado {numero}: vuelve a {_nombre_alm(c, m['origen_id'])}", op)
        else:
            q = sum(float(x["salida"]) - float(x["entrada"]) for x in rows if int(x["carrete_id"]) == kid)
            saldo = round(float(k["metros"]) + q, 2)
            c.execute(text("UPDATE iw_alm_carretes SET metros=:s, estado=IF(estado='agotado','en_uso',estado) WHERE id=:i"), {"s": saldo, "i": kid})
            inv._mov(c, kid, "ajuste", q, saldo, f"Anulado {numero}", op)
    c.execute(text("UPDATE iw_alm_conteos SET mov_id=0 WHERE mov_id=:i"), {"i": mid})


def _suma(rows, filtro) -> dict:
    out: dict = {}
    for x in rows:
        if filtro(x):
            k = (int(x["almacen_id"]), int(x["producto_id"]))
            out[k] = out.get(k, 0) + float(x["entrada"]) - float(x["salida"])
    return out


# ---------------------------------------------------------------- saldo inicial desde un conteo cerrado
@r.get("/almacen/conteos/{cid:int}/cruce")
def conteo_cruce(request: Request, cid: int):
    """Antes de aplicar: series contadas que ya figuran instaladas en un cliente (no cambia nada)."""
    tablas()
    cn = fila("SELECT c.*, a.nombre almacen FROM iw_alm_conteos c LEFT JOIN iw_almacenes a ON a.id=c.almacen_id WHERE c.id=:i", i=cid)
    if not cn:
        return inv._ir("/almacen/conteos", error="Ese conteo no existe")
    return inv._pagina(request, "alm_conteo_cruce.html", paso="conteo", titulo=f"Series ya instaladas · {cn['nombre']}", c=cn, x=series_uso.cruce(cid),
                       mat=[z for z in inv._resumen(cid) if z["control"] == "cantidad"])


@r.post("/almacen/conteos/{cid:int}/aplicar")
def aplicar_conteo(request: Request, cid: int, vista: list[int] = Form([]), almacen: list[int] = Form([]), material: str = Form("cero")):
    """El conteo cerrado pasa a ser el stock del almacén: lo contado reemplaza lo que decía el sistema. Las series ya instaladas
    quedan «En cliente» y no suman (`vista`: las que se mostraron en el cruce; `almacen`: las que se marcaron como presentes).
    Material por cantidad (Julio 23/12): por defecto arranca en cero y entra con un Ingreso; con `material=contado` entra lo contado."""
    tablas()
    op = inv._op(request)
    cn = fila("SELECT c.*, a.nombre almacen FROM iw_alm_conteos c LEFT JOIN iw_almacenes a ON a.id=c.almacen_id WHERE c.id=:i", i=cid)
    if not cn or cn["estado"] != "cerrado":
        return inv._ir(f"/almacen/conteos/{cid}", error="Primero cierra el conteo")
    if int(cn["mov_id"] or 0):
        return inv._ir(f"/almacen/conteos/{cid}", error="Este conteo ya se aplicó")
    pr = _prods()
    a = int(cn["almacen_id"])
    items = filas("SELECT id, producto_id, serie, cantidad FROM iw_alm_conteo_items WHERE conteo_id=:c", c=cid)
    fuera = {_serie(z["contada"]): z for z in series_uso.cruce(cid)["lista"]
             if (z["id"] not in almacen if z["id"] in vista else z["instalada"])}
    try:
        with engine.begin() as c:
            mid = int(c.execute(text("INSERT INTO iw_alm_movs (tipo, destino_id, referencia, conteo_id, op) VALUES ('inicial',:a,:r,:c,:o)"),
                                {"a": a, "r": f"Conteo: {cn['nombre']}"[:150], "c": cid, "o": op}).lastrowid)
            numero = _numerar(c, mid, "inicial")
            det = f"Conteo {cn['nombre']}"
            for pid in {int(i["producto_id"]) for i in items}:
                p = pr.get(pid)
                if not p or p["control"] == "metros":  # los metros ya están en sus carretes
                    continue
                if p["control"] == "cantidad":
                    if material != "contado":
                        continue
                    if not float(p["costo_prom"] or 0) and float(p["costo"] or 0):
                        c.execute(text("UPDATE iw_alm_productos SET costo_prom=:k WHERE producto_id=:p"), {"k": p["costo"], "p": pid})
                    contado = round(sum(float(i["cantidad"]) for i in items if int(i["producto_id"]) == pid), 2)
                    kx(c, a, pid, "inicial", contado - _st(c, a, pid), det, op, mid)
                    continue
                for s in {_serie(i["serie"]) for i in items if int(i["producto_id"]) == pid and _serie(i["serie"])}:
                    x = c.execute(text("SELECT * FROM iw_alm_series WHERE serie=:s FOR UPDATE"), {"s": s}).mappings().first()
                    if x and x["estado"] == "almacen" and int(x["almacen_id"]) == a:
                        continue
                    if x and x["estado"] == "almacen":
                        kx(c, int(x["almacen_id"]), int(x["producto_id"]), "inicial", -1, f"Contada en {cn['nombre']}", op, mid, serie=s)
                    _mover_serie(c, x, s, pid, a, "almacen", mid)
                    kx(c, a, pid, "inicial", 1, det, op, mid, serie=s)
                    if s in fuera:  # se instaló antes de aplicar: entra y sale en el mismo movimiento
                        u = fuera[s]
                        c.execute(text("UPDATE iw_alm_series SET estado='cliente', cliente_id=:c WHERE serie=:s"), {"c": u["cliente_id"], "s": s})
                        kx(c, a, pid, "salida", -1, f"Ya instalada: {u['nombre']}", op, mid, serie=s)
            c.execute(text("UPDATE iw_alm_conteos SET mov_id=:m WHERE id=:c"), {"m": mid, "c": cid})
    except Error as e:
        return inv._ir(f"/almacen/conteos/{cid}", error=str(e))
    return inv._ir(f"/almacen/kardex/mov/{mid}", ok=f"{numero}: el conteo ya es el stock de {cn.get('almacen') or 'este almacén'}"
                   + (f". {len(fuera)} series ya instaladas quedaron «En cliente»" if fuera else ""))


# ---------------------------------------------------------------- equipos instalados antes de aplicar el conteo: su vale de salida
@r.get("/almacen/conteos/{cid:int}/instaladas")
def instaladas_ver(request: Request, cid: int):
    """Equipos ya instalados que pueden pasar a su propio vale de salida (no cambia nada)."""
    tablas()
    cn = fila("SELECT c.*, a.nombre almacen FROM iw_alm_conteos c LEFT JOIN iw_almacenes a ON a.id=c.almacen_id WHERE c.id=:i", i=cid)
    if not cn or not int(cn["mov_id"] or 0):
        return inv._ir(f"/almacen/conteos/{cid}" if cn else "/almacen/conteos", error="Primero aplica el conteo" if cn else "Ese conteo no existe")
    return inv._pagina(request, "alm_instaladas.html", paso="kardex", titulo="Equipos ya instalados", c=cn, x=series_uso.historial(cid),
                       prods=sorted(((i, p["producto"]) for i, p in _prods().items() if p["control"] == "serie" and p["activo"]), key=lambda z: z[1]))


@r.post("/almacen/conteos/{cid:int}/instaladas")
async def instaladas_pasar(request: Request, cid: int):
    """Cada equipo queda con su salida: cliente, trabajo, técnico y fecha real. El stock disponible no cambia: los contados ya habían
    salido dentro del saldo inicial y los que no se contaron entran y salen."""
    tablas()
    f = await request.form()
    op, volver = inv._op(request), f"/almacen/conteos/{cid}/instaladas"
    elegidas = {str(k) for k in f.getlist("clave")}
    lista = [z for z in series_uso.historial(cid)["lista"] if z["clave"] in elegidas]
    for z in lista:
        if not z["contada"]:
            pid = str(f.get(f"pid_{z['clave']}") or "")
            z["pid"] = int(pid) if pid.isdigit() else 0
            if not z["pid"]:
                return inv._ir(volver, error=f"Elige el producto de la serie {z['serie']}")
    if not lista:
        return inv._ir(volver, error="Marca al menos un equipo")
    try:
        with engine.begin() as c:
            cn = c.execute(text("SELECT almacen_id, mov_id FROM iw_alm_conteos WHERE id=:i FOR UPDATE"), {"i": cid}).mappings().first()
            a, ini = int(cn["almacen_id"]), int(cn["mov_id"] or 0)
            if not ini:
                raise Error("El conteo ya no está aplicado")
            nuevos: dict[int, list[str]] = {}
            for z in lista:
                if not z["contada"]:
                    nuevos.setdefault(z["pid"], []).append(z["serie"])
                    continue
                n = c.execute(text("DELETE FROM iw_alm_kardex WHERE mov_id=:m AND serie=:s AND tipo='salida'"), {"m": ini, "s": z["serie"]}).rowcount
                n2 = c.execute(text("UPDATE iw_alm_series SET estado='almacen', cliente_id=0 WHERE serie=:s AND estado='cliente' AND mov_id=:m"),
                               {"m": ini, "s": z["serie"]}).rowcount
                if n != 1 or n2 != 1:
                    raise Error(f"La serie {z['serie']} tuvo otro movimiento: vuelve a cargar la lista")
            if nuevos:
                registrar(c, "ingreso", {"destino": a, "motivo": "otro", "documento": "Fuera del conteo",
                                         "notas": "Equipos que no estaban en el conteo y ya se habían instalado: entran para registrar su salida"},
                          [{"pid": p, "series": s} for p, s in nuevos.items()], op)
            for z in lista:
                mid, _n = registrar(c, "salida", {
                    "origen": a, "referencia": z["trabajo"] + (f" · {z['nombre']}" if z["nombre"] else ""), "motivo": series_uso.AUTO,
                    "ref_tipo": z["tipo"], "ref_id": z["id"], "cliente": z["cliente_id"],
                    "notas": f"Instalado antes de llevar el almacén; registrado el {datetime.now():%d/%m/%Y}"},
                    [{"pid": z["pid"], "series": [z["serie"]]}], z["login"] or op)
                # el vale lleva la fecha real; la línea del libro queda en la fecha de hoy para no dejar saldos negativos hacia atrás
                c.execute(text("UPDATE iw_alm_movs SET creado=:f WHERE id=:m"), {"f": z["fecha"], "m": mid})
                c.execute(text("UPDATE iw_alm_kardex SET detalle=LEFT(CONCAT(detalle,:d),255) WHERE mov_id=:m"),
                          {"d": f" · instalado el {z['fecha']:%d/%m/%Y}", "m": mid})
    except Error as e:
        return inv._ir(volver, error=str(e))
    return inv._ir("/almacen/kardex/movimientos?tipo=salida", ok=f"{len(lista)} equipos instalados ya tienen su salida. El stock disponible no cambió")


# ---------------------------------------------------------------- el técnico: mi stock
@r.get("/almacen/kardex/moviles")
@r.get("/almacen/mi-stock")
def mi_stock(request: Request, alm: int = 0):
    tablas()
    moviles()
    gestor = _puede(request, MENU)
    mios = _mis_moviles(request)
    todos = [a for a in _almacenes() if a["tipo"] == "movil"]
    if alm and (alm in mios or gestor):
        aid = alm
    else:
        aid = mios[0] if mios else 0
    a = next((x for x in todos if x["id"] == aid), None)
    pr = _prods()
    items = []
    cats = cats_a_cargo() if aid else set()
    if aid:
        for x in filas("SELECT producto_id, SUM(entrada-salida) n FROM iw_alm_kardex WHERE almacen_id=:a GROUP BY producto_id HAVING ABS(n)>0.001", a=aid):
            p = pr.get(int(x["producto_id"]), {"producto": "?", "unidad": "", "control": "cantidad", "foto": None})
            it = {**p, "n": round(float(x["n"]), 2), "series": [], "carretes": []}
            it["a_cargo"] = p.get("categoria") in cats
            it["valor"] = round(it["n"] * _costo(p), 2)
            if p["control"] == "serie":
                it["series"] = [s["serie"] for s in filas("SELECT serie FROM iw_alm_series WHERE almacen_id=:a AND producto_id=:p AND estado='almacen' "
                                                          "ORDER BY serie", a=aid, p=x["producto_id"])]
            elif p["control"] == "metros":
                it["carretes"] = filas("SELECT id, etiqueta, metros FROM iw_alm_carretes WHERE almacen_id=:a AND producto_id=:p "
                                       "AND estado IN ('disponible','en_uso') ORDER BY etiqueta", a=aid, p=x["producto_id"])
            items.append(it)
        items.sort(key=lambda z: z["producto"])
    pend = filas("SELECT m.*, o.nombre origen, l.nombre quien FROM iw_alm_movs m LEFT JOIN iw_almacenes o ON o.id=m.origen_id "
                 "LEFT JOIN login l ON l.id=m.op WHERE m.destino_id=:a AND m.estado='por_recibir' ORDER BY m.id", a=aid) if aid else []
    ult = filas("SELECT m.*, o.nombre origen, d.nombre destino FROM iw_alm_movs m LEFT JOIN iw_almacenes o ON o.id=m.origen_id "
                "LEFT JOIN iw_almacenes d ON d.id=m.destino_id WHERE (m.origen_id=:a OR m.destino_id=:a) ORDER BY m.id DESC LIMIT 15", a=aid) if aid else []
    cargo = [x for x in items if x["a_cargo"]]
    resumen = []
    if gestor and not a:  # Kardex › Móviles de técnicos: cuánto tiene a cargo cada uno
        tot: dict[int, dict] = {}
        for x in bienes_a_cargo([m["id"] for m in todos]):
            t = tot.setdefault(x["almacen_id"], {"n": 0.0, "valor": 0.0})
            t["n"] += x["n"]
            t["valor"] += x["valor"]
        resumen = [{**m, **tot[m["id"]]} for m in todos if m["id"] in tot]
    return inv._pagina(request, "alm_mi_stock.html", titulo="Mi stock", a=a, aid=aid, pend=pend, ult=ult, gestor=gestor, resumen=resumen,
                       items=[x for x in items if not x["a_cargo"]], cargo=cargo, cargo_total=round(sum(x["valor"] for x in cargo), 2),
                       moviles=todos if gestor else [x for x in todos if x["id"] in mios], tipos=TIPOS, estados=ESTADOS)


@r.get("/almacen/a-cargo/{pid:int}")
def acta_a_cargo(request: Request, pid: int):
    """Acta de entrega y custodia: lo que la persona tiene hoy a su cargo, con valor y firmas (para entregar y para liquidar)."""
    tablas()
    from . import crm
    x = fila("SELECT p.id, p.nombre, p.dni, p.rol, p.area, p.activo, p.fecha_ingreso, p.fecha_salida FROM iw_crm_personal p WHERE p.id=:i AND p.interno=0",
             i=pid)
    bc = a_cargo_de(pid) if x else {"almacenes": []}
    propio = bool(set(bc["almacenes"]) & set(_mis_moviles(request)))
    if not x or not (_puede(request, MENU) or propio or (_puede(request, "crm/personal/editar") and crm._en_alcance(request, pid))):
        return inv._ir("/almacen/mi-stock", error="No puedes ver esa acta")
    from . import crud, rrhh
    emp = crud.ajustes_leer(["nombre_empresa", "direccion_empresa", "ruc_empresa"])
    alm = ", ".join(a["nombre"] for a in _almacenes() if a["id"] in bc["almacenes"])
    return inv._pagina(request, "alm_acta.html", titulo=f"Acta de bienes a cargo · {x['nombre']}", x=x, bc=bc, emp=emp, alm=alm,
                       rol=rrhh.ROLES.get(x["rol"] or "", ""), hoy=datetime.now(), gestor=_puede(request, MENU))


# ---------------------------------------------------------------- materiales usados en un trabajo (bandeja del técnico)
def _trabajo(request, tipo: str, tid: int) -> dict:
    """Instalación (venta) u orden de trabajo, si el usuario puede declarar sus materiales."""
    from . import ordenes, tecnico, ventas_campo as vc
    if tipo == "venta":
        v = vc._venta(tid)
        if not v or not (tecnico._es_mia(request, v) or _puede(request, MENU)):
            raise Error("Ese trabajo no está asignado a ti")
        s = tecnico._servicio_de(v, tecnico._servicios(int(v["cliente_id"] or 0))) if v["cliente_id"] else None
        return {"tipo": tipo, "id": tid, "titulo": f"Instalación Nº {tid}", "cliente": int(v["cliente_id"] or 0),
                "nombre": v.get("nombre") or v.get("cliente") or "", "volver": f"/erp/tecnico/{tid}", "tecnico_login": int(v["tecnico_id"] or 0),
                "onu": ((s or {}).get("onu_sn") or "").strip().upper(), "abierto": v["estado"] in ("asignada", "en_curso", "reprogramada", "instalada")}
    o = fila("SELECT o.*, p.operador_id FROM iw_erp_ordenes o LEFT JOIN iw_crm_personal p ON p.id=o.tecnico_id WHERE o.id=:i", i=tid)
    if not o:
        raise Error("La orden no existe")
    if not _puede(request, MENU):
        try:
            ordenes._mia(request, tid)
        except ValueError as e:
            raise Error(str(e))
    return {"tipo": "orden", "id": tid, "titulo": f"Orden Nº {tid} · {str(o['tipo']).replace('_', ' ').capitalize()}", "cliente": int(o["cliente_id"] or 0),
            "nombre": o["nombre"] or "", "volver": "/erp/tecnico", "tecnico_login": int(o["operador_id"] or 0),
            "onu": (o.get("onu_nueva") or "").strip().upper(),
            "abierto": not (o["tipo"] in ("planta_externa", "planta_interna") and o["estado"] in ("pendiente", "asignada"))}  # planta: primero Iniciar


def _movil_para(request, t: dict) -> int:
    mios = _mis_moviles(request)
    if mios:
        return mios[0]
    return int(valor("SELECT a.id FROM iw_almacenes a JOIN iw_crm_personal p ON p.id=a.responsable_id WHERE a.tipo='movil' AND p.operador_id=:o "
                     "LIMIT 1", o=t["tecnico_login"]) or 0)


def materiales_de(tipo: str, tid: int) -> list[dict]:
    if not listo():
        return []
    return [dict(x) for x in filas(
        "SELECT p.producto, k.serie, c.etiqueta, SUM(k.salida-k.entrada) n, COALESCE(NULLIF(e.unidad,''),'unidades') unidad, m.id mov_id "
        "FROM iw_alm_movs m JOIN iw_alm_kardex k ON k.mov_id=m.id AND k.tipo<>'anulacion' JOIN productos p ON p.id=k.producto_id "
        "LEFT JOIN iw_alm_productos e ON e.producto_id=p.id LEFT JOIN iw_alm_carretes c ON c.id=k.carrete_id "
        "WHERE m.ref_tipo=:t AND m.ref_id=:i AND m.estado<>'anulado' GROUP BY m.id, k.producto_id, k.serie, k.carrete_id ORDER BY m.id, p.producto",
        t=tipo, i=tid)]


@r.get("/almacen/consumo/{tipo}/{tid:int}")
def consumo(request: Request, tipo: str, tid: int):
    tablas()
    moviles()
    try:
        t = _trabajo(request, tipo, tid)
    except Error as e:
        return inv._ir("/erp/tecnico", error=str(e))
    aid = _movil_para(request, t)
    a = fila("SELECT nombre FROM iw_almacenes WHERE id=:i", i=aid) if aid else None
    pr = _prods()
    stock_ = []
    cats = cats_a_cargo()
    if aid:
        for x in filas("SELECT producto_id, SUM(entrada-salida) n FROM iw_alm_kardex WHERE almacen_id=:a GROUP BY producto_id HAVING n>0.001", a=aid):
            p = pr.get(int(x["producto_id"]))
            if p and p["categoria"] not in cats:  # herramientas y EPP son a cargo: no se gastan en un trabajo
                stock_.append({"id": int(x["producto_id"]), "producto": p["producto"], "control": p["control"], "unidad": p["unidad"],
                               "foto": p.get("foto"), "n": round(float(x["n"]), 2)})
        stock_.sort(key=lambda z: z["producto"])
    hechos = materiales_de(t["tipo"], tid)
    lid = inv._op(request)
    movs = {int(x["mov_id"]) for x in hechos}
    quitar = {mid for mid in movs if valor("SELECT 1 FROM iw_alm_movs WHERE id=:i AND DATE(creado)=CURDATE() AND motivo<>:mo AND (op=:o OR :g)", i=mid, o=lid, mo=series_uso.AUTO,
                                           g=1 if _puede(request, "almacen/productos/eliminar") else 0)}
    sug = t["onu"] if t["onu"] and valor("SELECT 1 FROM iw_alm_series WHERE serie=:s AND almacen_id=:a AND estado='almacen'", s=t["onu"], a=aid) else ""
    return inv._pagina(request, "alm_consumo.html", titulo="Materiales usados", t=t, aid=aid, almacen=(a or {}).get("nombre", ""), stock=stock_,
                       hechos=hechos, quitar=quitar, sug=sug)


@r.post("/almacen/consumo/{tipo}/{tid:int}")
async def consumo_guardar(request: Request, tipo: str, tid: int):
    tablas()
    try:
        datos = await request.json()
        t = _trabajo(request, tipo, tid)
        if not t.get("abierto", True):
            raise Error("Pulsa Iniciar en el trabajo antes de registrar materiales")
        aid = _movil_para(request, t)
        if not aid:
            raise Error("No tienes almacén móvil: pide al almacén que te registre")
        ref = f"{t['titulo']}" + (f" · {t['nombre']}" if t["nombre"] else "")
        cats, pr = cats_a_cargo(), _prods()
        for ln in list(datos.get("lineas") or []):
            p = pr.get(int(ln.get("pid") or 0)) or {}
            if p.get("categoria") in cats:
                raise Error(f"«{p['producto']}» es un bien a tu cargo ({p['categoria']}): no se gasta en un trabajo. "
                            "Si se perdió o se malogró, avisa al almacén para darlo de baja")
        with engine.begin() as c:
            _mid, numero = registrar(c, "salida", {"origen": aid, "referencia": ref[:150], "ref_tipo": t["tipo"], "ref_id": tid,
                                                   "cliente": t["cliente"], "notas": datos.get("notas") or ""},
                                     list(datos.get("lineas") or []), inv._op(request))
    except Error as e:
        return {"ok": False, "error": str(e)}
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "Datos no válidos"}
    return {"ok": True, "url": f"/almacen/consumo/{t['tipo']}/{tid}?ok=" + f"Materiales registrados ({numero})"}


@r.post("/almacen/consumo/{tipo}/{tid:int}/quitar/{mid:int}")
def consumo_quitar(request: Request, tipo: str, tid: int, mid: int):
    """El técnico corrige lo declarado el mismo día: se anula ese vale y todo vuelve a su stock."""
    volver = f"/almacen/consumo/{tipo}/{tid}"
    try:
        _trabajo(request, tipo, tid)
        with engine.begin() as c:
            m = c.execute(text("SELECT * FROM iw_alm_movs WHERE id=:i AND ref_tipo=:t AND ref_id=:r FOR UPDATE"), {"i": mid, "t": tipo, "r": tid}).mappings().first()
            if not m or m["estado"] == "anulado":
                raise Error("Ya no está")
            if m["motivo"] == series_uso.AUTO:
                raise Error("Ese equipo salió solo al instalarlo: si lo cambiaste, usa el cambio de equipo del trabajo")
            if not (_puede(request, "almacen/productos/eliminar") or (int(m["op"]) == inv._op(request) and m["creado"].date() == datetime.now().date())):
                raise Error("Solo se puede corregir el mismo día; pide al almacén que lo anule")
            _anular(c, m, inv._op(request), "Corrección del técnico")
    except Error as e:
        return inv._ir(volver, error=str(e))
    return inv._ir(volver, ok="Quitado: el material volvió a tu stock")
