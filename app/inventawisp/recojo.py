"""Recojo de equipos (Julio 18/12/2026): cuando un cliente se retira o pasa N días suspendido, se crea sola una orden
«Recojo de equipos». El técnico marca cada equipo (recogido, no entregó, dañado) desde su celular y cierra la orden;
luego el almacén valida lo recibido: entra al almacén por Kardex (ingreso «recojo») y lo no devuelto queda listado.

- Seguimiento en iw_recojo_seg: desde cuándo el cliente está RETIRADO o SUSPENDIDO. La primera vez se «siembran» todos los
  clientes que ya estaban así, sin crear órdenes (eran 2 900 entre retirados y suspendidos).
- Si el cliente vuelve a ACTIVO antes del recojo, la orden pendiente o asignada se anula sola.
"""
import json
import threading
from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from sqlalchemy import text

from . import ordenes as od
from . import ventas_campo as vc
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/erp/recojos"
EST = {"pendiente": ("Por marcar", "#8a96a3"), "recogido": ("Recogido", "#00acac"), "no_entrego": ("No lo entregó", "#e05545"),
       "danado": ("Recogido dañado", "#f59c1a")}
_LOCK = threading.Lock()


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_recojo_items (id INT AUTO_INCREMENT PRIMARY KEY, orden_id INT NOT NULL, cliente_id INT NOT NULL DEFAULT 0, "
            "descripcion VARCHAR(120) NOT NULL DEFAULT '', serie VARCHAR(60) NOT NULL DEFAULT '', producto_id INT NOT NULL DEFAULT 0, "
            "estado VARCHAR(12) NOT NULL DEFAULT 'pendiente', nota VARCHAR(255) NOT NULL DEFAULT '', marcado DATETIME NULL, "
            "validado DATETIME NULL, validado_por INT NOT NULL DEFAULT 0, mov_id INT NOT NULL DEFAULT 0, KEY k_o (orden_id), KEY k_c (cliente_id)) "
            "DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_recojo_seg (cliente_id INT PRIMARY KEY, estado VARCHAR(12) NOT NULL, desde DATETIME NOT NULL, "
            "orden_id INT NOT NULL DEFAULT 0) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_recojo_intentos (id INT AUTO_INCREMENT PRIMARY KEY, orden_id INT NOT NULL, fecha DATETIME NOT NULL, "
            "tecnico_id INT NOT NULL DEFAULT 0, motivo VARCHAR(255) NOT NULL DEFAULT '', propuesta DATE NULL, KEY k_o (orden_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_recojo_cfg (clave VARCHAR(30) PRIMARY KEY, valor VARCHAR(60) NOT NULL) DEFAULT CHARSET=utf8mb4"))


def cfg(clave: str, defecto: str = "") -> str:
    v = valor("SELECT valor FROM iw_recojo_cfg WHERE clave=:k", k=clave)
    return str(v) if v is not None else defecto


def _set_cfg(c, clave: str, v: str):
    c.execute(text("INSERT INTO iw_recojo_cfg (clave, valor) VALUES (:k,:v) ON DUPLICATE KEY UPDATE valor=:v"), {"k": clave, "v": v})


def dias_suspendido() -> int:
    try:
        return max(0, int(cfg("dias_susp", "30")))
    except ValueError:
        return 30


# ---------------------------------------------------------------- equipos del cliente
def _prefill(c, oid: int, cid: int):
    """Equipos que el cliente tiene en su casa: ONU de cada servicio y series que salieron a su nombre por Kardex."""
    if c.execute(text("SELECT COUNT(*) FROM iw_recojo_items WHERE orden_id=:o"), {"o": oid}).scalar():
        return
    vistos, items = set(), []
    if cid:
        for o in _onus_de(cid):  # ONU registrada en InventaOLT para este cliente (por servicio, PPPoE o DNI)
            sn = "".join(ch for ch in str(o.get("sn") or "").upper() if ch.isalnum())
            if sn and sn not in vistos:
                vistos.add(sn)
                pid = c.execute(text("SELECT producto_id FROM iw_alm_series WHERE serie=:s"), {"s": sn}).scalar() if _hay_kardex(c) else 0
                items.append((("ONU " + str(o.get("tipo") or o.get("modelo") or "").strip()).strip()[:120], sn, int(pid or 0)))
        for s in c.execute(text("SELECT onu_sn FROM tblservicios WHERE idcliente=:c AND onu_sn IS NOT NULL AND onu_sn<>''"), {"c": cid}).scalars():
            sn = str(s).strip().upper()
            if sn and sn not in vistos:
                vistos.add(sn)
                pid = c.execute(text("SELECT producto_id FROM iw_alm_series WHERE serie=:s"), {"s": sn}).scalar() if _hay_kardex(c) else 0
                items.append(("ONU", sn, int(pid or 0)))
        if _hay_kardex(c):
            for x in c.execute(text("SELECT s.serie, s.producto_id, p.producto FROM iw_alm_series s JOIN productos p ON p.id=s.producto_id "
                                    "WHERE s.cliente_id=:c AND s.estado='cliente'"), {"c": cid}).mappings():
                if x["serie"] not in vistos:
                    vistos.add(x["serie"])
                    items.append((x["producto"][:120], x["serie"], int(x["producto_id"])))
    if not items:
        items.append(("Equipo del cliente (ONU / router)", "", 0))
    for d, s, p in items:
        c.execute(text("INSERT INTO iw_recojo_items (orden_id, cliente_id, descripcion, serie, producto_id) VALUES (:o,:c,:d,:s,:p)"),
                  {"o": oid, "c": cid, "d": d, "s": s, "p": p})


def _onus_de(cid: int) -> list[dict]:
    try:
        from . import olt
        return [o for o in olt.datos()["onus"] if int(o.get("idcliente") or 0) == cid]
    except Exception:  # noqa: BLE001
        return []


def _hay_kardex(c) -> bool:
    return bool(c.execute(text("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='iw_alm_series'")).scalar())


def items(oid: int) -> list[dict]:
    tablas()
    return [dict(x) for x in filas("SELECT i.*, p.producto FROM iw_recojo_items i LEFT JOIN productos p ON p.id=i.producto_id "
                                   "WHERE i.orden_id=:o ORDER BY i.id", o=oid)]


def _num(v) -> int:
    """Número entero de un campo del formulario; 0 si viene vacío o con algo que no es número."""
    try:
        return int(str(v or "0").strip())
    except ValueError:
        return 0


def items_de(oids: list[int]) -> dict[int, list[dict]]:
    """Los equipos de varias órdenes en una sola consulta (la lista de recojos tenía cientos de órdenes)."""
    out: dict[int, list[dict]] = {}
    if not oids:
        return out
    tablas()
    lst = ",".join(str(int(o)) for o in oids)
    for x in filas("SELECT i.*, p.producto FROM iw_recojo_items i LEFT JOIN productos p ON p.id=i.producto_id "
                   f"WHERE i.orden_id IN ({lst}) ORDER BY i.id"):
        out.setdefault(int(x["orden_id"]), []).append(dict(x))
    return out


def resumen(oid: int) -> dict:
    xs = items(oid)
    return {"total": len(xs), "marcados": sum(1 for x in xs if x["estado"] != "pendiente")}


def pendientes_de_marcar(oid: int) -> int:
    tablas()
    with engine.begin() as c:
        o = c.execute(text("SELECT cliente_id FROM iw_erp_ordenes WHERE id=:i"), {"i": oid}).scalar()
        _prefill(c, oid, int(o or 0))
    return int(valor("SELECT COUNT(*) FROM iw_recojo_items WHERE orden_id=:o AND estado='pendiente'", o=oid) or 0)


# ---------------------------------------------------------------- creación automática
def _crear_orden(c, cid: int, motivo: str) -> int:
    u = c.execute(text("SELECT id, nombre, direccion_principal, movil, telefono FROM usuarios WHERE id=:i"), {"i": cid}).mappings().first()
    if not u:
        return 0
    d = {"tipo": "recojo", "prioridad": "normal", "cliente_id": cid, "nombre": (u["nombre"] or "")[:180],
         "direccion": (u["direccion_principal"] or "")[:250], "telefono": (u["movil"] or u["telefono"] or "")[:60],
         "detalle": f"Recoger los equipos del cliente: {motivo}.", "creado_por": 0, "estado": "pendiente", "coordenadas": od._gps_cliente(cid)}
    oid = int(c.execute(text(f"INSERT INTO iw_erp_ordenes ({', '.join(d)}) VALUES ({', '.join(':' + k for k in d)})"), d).lastrowid)
    _prefill(c, oid, cid)
    return oid


def al_retirar(c, cid: int):
    """Dentro de la transacción del retiro, ANTES de borrar sus servicios (ahí está la serie de la ONU)."""
    abierta = c.execute(text("SELECT id FROM iw_erp_ordenes WHERE cliente_id=:c AND tipo='recojo' AND estado IN ('pendiente','asignada','en_curso') "
                             "LIMIT 1"), {"c": cid}).scalar()
    oid = int(abierta or 0) or _crear_orden(c, cid, "se retiró")
    c.execute(text("INSERT INTO iw_recojo_seg (cliente_id, estado, desde, orden_id) VALUES (:c,'RETIRADO',NOW(),:o) "
                   "ON DUPLICATE KEY UPDATE estado='RETIRADO', desde=NOW(), orden_id=:o"), {"c": cid, "o": oid or -3})


def _recogido_desde(c, cid: int, desde: datetime):
    """Un recojo ya cerrado solo vale si es posterior a la última instalación: el cliente que volvió sobre su misma ficha
    (Julio 22/12) tiene equipos nuevos, aunque se le hayan recogido los de su período anterior."""
    import re
    lim = desde - timedelta(days=400)
    d = c.execute(text("SELECT data_retirado FROM tblavisouser WHERE cliente=:c"), {"c": cid}).scalar() or ""
    if isinstance(d, bytes):
        d = d.decode("utf-8", "ignore")
    ins = max(re.findall(r's:9:"instalado";s:10:"(\d{4}-\d\d-\d\d)"', d), default="")
    return max(lim, datetime.fromisoformat(ins)) if ins > "1971" else lim


def barrido() -> dict:
    """Crea las órdenes de recojo que tocan y anula las de clientes que volvieron a ACTIVO."""
    if not _LOCK.acquire(blocking=False):
        return {}
    try:
        tablas()
        od.tablas()
        ahora = datetime.now()
        actual = {int(x["id"]): x["estado"] for x in filas("SELECT id, estado FROM usuarios WHERE estado IN ('RETIRADO','SUSPENDIDO')")}
        out = {"creadas": 0, "anuladas": 0}
        if cfg("sembrado") == "si" and cfg("sembrado_anio") != "si":
            out["sembrados_anio"] = sembrar_anio()
        with engine.begin() as c:
            if cfg("sembrado") != "si":  # primera vez: los que ya estaban así no generan orden
                for cid, e in actual.items():
                    c.execute(text("INSERT IGNORE INTO iw_recojo_seg (cliente_id, estado, desde, orden_id) VALUES (:c,:e,:d,-1)"),
                              {"c": cid, "e": e, "d": ahora})
                _set_cfg(c, "sembrado", "si")
                return {"sembrados": len(actual)}
            seg = {int(x["cliente_id"]): dict(x) for x in c.execute(text("SELECT * FROM iw_recojo_seg")).mappings()}
            for cid in [k for k in seg if k not in actual]:  # volvió a ACTIVO (o se borró)
                out["anuladas"] += c.execute(text(
                    "UPDATE iw_erp_ordenes SET estado='anulada', cerrado=NOW(), nota_cierre='El cliente volvió a estar activo: ya no hay que recoger' "
                    "WHERE cliente_id=:c AND tipo='recojo' AND estado IN ('pendiente','asignada')"), {"c": cid}).rowcount
                c.execute(text("DELETE FROM iw_recojo_seg WHERE cliente_id=:c"), {"c": cid})
            for cid, e in actual.items():
                s = seg.get(cid)
                if not s or s["estado"] != e:
                    abierta = c.execute(text("SELECT id FROM iw_erp_ordenes WHERE cliente_id=:c AND tipo='recojo' AND estado IN "
                                             "('pendiente','asignada','en_curso') LIMIT 1"), {"c": cid}).scalar()
                    c.execute(text("INSERT INTO iw_recojo_seg (cliente_id, estado, desde, orden_id) VALUES (:c,:e,:d,:o) "
                                   "ON DUPLICATE KEY UPDATE estado=:e, desde=:d, orden_id=:o"), {"c": cid, "e": e, "d": ahora, "o": int(abierta or 0)})
                    s = {"estado": e, "desde": ahora, "orden_id": int(abierta or 0)}
                if int(s["orden_id"]) != 0:
                    continue
                if e == "SUSPENDIDO" and s["desde"] > ahora - timedelta(days=dias_suspendido()):
                    continue
                # ¿ya se recogió todo antes? (p. ej. retirado después de un recojo por suspensión)
                if c.execute(text("SELECT COUNT(*) FROM iw_erp_ordenes WHERE cliente_id=:c AND tipo='recojo' AND estado='cerrada' AND cerrado>=:d"),
                             {"c": cid, "d": _recogido_desde(c, cid, s["desde"])}).scalar() and e == "RETIRADO" and \
                        not c.execute(text("SELECT COUNT(*) FROM iw_recojo_items i JOIN iw_erp_ordenes o ON o.id=i.orden_id WHERE o.cliente_id=:c "
                                           "AND o.tipo='recojo' AND i.estado='no_entrego'"), {"c": cid}).scalar():
                    c.execute(text("UPDATE iw_recojo_seg SET orden_id=-2 WHERE cliente_id=:c"), {"c": cid})
                    continue
                motivo = "se retiró" if e == "RETIRADO" else f"lleva más de {dias_suspendido()} días suspendido"
                oid = _crear_orden(c, cid, motivo)
                c.execute(text("UPDATE iw_recojo_seg SET orden_id=:o WHERE cliente_id=:c"), {"o": oid or -3, "c": cid})
                out["creadas"] += 1 if oid else 0
        return out
    finally:
        _LOCK.release()


def barrido_fondo():
    threading.Thread(target=lambda: _seguro(barrido), daemon=True).start()


def _seguro(f):
    try:
        f()
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- técnico
@r.get("/erp/recojo/{oid:int}")
def tecnico(request: Request, oid: int):
    tablas()
    try:
        o = od._mia(request, oid)
    except ValueError as e:
        return vc._ir("/erp/tecnico", error=str(e))
    if o["tipo"] != "recojo":
        return vc._ir("/erp/tecnico", error="No es una orden de recojo")
    with engine.begin() as c:
        _prefill(c, oid, int(o["cliente_id"] or 0))
    from .main import pagina
    return pagina(request, "rec_tecnico.html", titulo="Equipos a recoger", o=o, items=items(oid), est=EST, motivos=MOTIVOS,
                  intentos=intentos([oid]).get(oid, []),
                  abierta=o["estado"] in ("asignada", "en_curso", "pendiente"), ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""))


@r.post("/erp/recojo/{oid:int}")
async def tecnico_guardar(request: Request, oid: int):
    tablas()
    f = await request.form()
    volver = f"/erp/recojo/{oid}"
    try:
        o = od._mia(request, oid)
        if o["estado"] not in ("asignada", "en_curso", "pendiente"):
            raise ValueError("La orden ya está cerrada")
        with engine.begin() as c:
            for k, v in f.items():
                if k.startswith("est_") and v in EST:
                    iid = int(k[4:])
                    c.execute(text("UPDATE iw_recojo_items SET estado=:e, nota=:n, marcado=IF(:e='pendiente', NULL, NOW()) "
                                   "WHERE id=:i AND orden_id=:o AND validado IS NULL"),
                              {"e": v, "n": " ".join(str(f.get(f"nota_{iid}") or "").split())[:255], "i": iid, "o": oid})
            desc = " ".join(str(f.get("nuevo_desc") or "").split())[:120]
            serie = "".join(str(f.get("nuevo_serie") or "").split()).upper()[:60]
            if desc or serie:
                c.execute(text("INSERT INTO iw_recojo_items (orden_id, cliente_id, descripcion, serie, estado, marcado) VALUES (:o,:c,:d,:s,'recogido',NOW())"),
                          {"o": oid, "c": int(o["cliente_id"] or 0), "d": desc or "Equipo", "s": serie})
            q = f.get("quitar")
            if q and str(q).isdigit():
                c.execute(text("DELETE FROM iw_recojo_items WHERE id=:i AND orden_id=:o AND validado IS NULL"), {"i": int(q), "o": oid})
    except ValueError as e:
        return vc._ir(volver, error=str(e))
    falta = pendientes_de_marcar(oid)
    return vc._ir(volver, ok="Guardado" + (f": faltan marcar {falta}" if falta else ". Ya puedes cerrar la orden desde tu agenda"))


# ---------------------------------------------------------------- almacén: validar
def _alm():
    from . import kardex
    return kardex


@r.get(BASE)
def lista(request: Request, ver: str = "validar"):
    tablas()
    od.tablas()
    k = _alm()
    k.tablas()
    base = ("SELECT o.id, o.cliente_id, o.nombre, o.direccion, o.telefono, o.estado, o.creado, o.cerrado, o.nota_cierre, t.nombre ntecnico, u.estado est_cli, "
            "IF(u.estado='RETIRADO', a.fecha_retirado, DATE(a.fecha_suspendido)) baja FROM iw_erp_ordenes o "
            "LEFT JOIN iw_crm_personal t ON t.id=o.tecnico_id LEFT JOIN usuarios u ON u.id=o.cliente_id LEFT JOIN tblavisouser a ON a.cliente=o.cliente_id "
            "WHERE o.tipo='recojo' ")
    if ver == "validar":
        ords = filas(base + "AND o.estado='cerrada' AND EXISTS (SELECT 1 FROM iw_recojo_items i WHERE i.orden_id=o.id AND i.estado IN "
                     "('recogido','danado') AND i.validado IS NULL) ORDER BY o.cerrado")
    elif ver == "abiertas":
        ords = filas(base + "AND o.estado IN ('pendiente','asignada','en_curso') ORDER BY baja IS NULL, baja DESC, o.id DESC")
    elif ver == "no_devueltos":
        ords = filas(base + "AND o.estado='cerrada' AND EXISTS (SELECT 1 FROM iw_recojo_items i WHERE i.orden_id=o.id AND i.estado='no_entrego')"
                     " AND NOT EXISTS (SELECT 1 FROM iw_erp_ordenes o2 WHERE o2.cliente_id=o.cliente_id AND o2.tipo='recojo' AND o2.id>o.id AND o2.estado<>'anulada') "
                     "ORDER BY o.cerrado DESC LIMIT 300")
    else:
        ords = filas(base + "AND o.estado='cerrada' ORDER BY o.cerrado DESC LIMIT 200")
    out = []
    its = intentos([int(o["id"]) for o in ords])
    vend = vendedores_de([int(o["cliente_id"]) for o in ords if o["cliente_id"]])
    todos = items_de([int(o["id"]) for o in ords])
    for o in ords:
        o = dict(o)
        o["items"] = todos.get(int(o["id"]), [])
        o["intentos"] = its.get(int(o["id"]), [])
        o["vendedor"] = vend.get(int(o["cliente_id"] or 0), "")
        b = o.get("baja")
        if b and not str(b).startswith("0000"):
            hoy = datetime.now().date()
            o["mes_baja"] = (hoy.year - b.year) * 12 + hoy.month - b.month
        else:
            o["mes_baja"] = None
        out.append(o)
    cuenta = {"validar": valor("SELECT COUNT(DISTINCT o.id) FROM iw_erp_ordenes o JOIN iw_recojo_items i ON i.orden_id=o.id WHERE o.tipo='recojo' "
                               "AND o.estado='cerrada' AND i.estado IN ('recogido','danado') AND i.validado IS NULL"),
              "abiertas": valor("SELECT COUNT(*) FROM iw_erp_ordenes WHERE tipo='recojo' AND estado IN ('pendiente','asignada','en_curso')"),
              "no_devueltos": valor("SELECT COUNT(DISTINCT orden_id) FROM iw_recojo_items i JOIN iw_erp_ordenes o ON o.id=i.orden_id "
                                    "WHERE o.estado='cerrada' AND i.estado='no_entrego'"
                                    " AND NOT EXISTS (SELECT 1 FROM iw_erp_ordenes o2 WHERE o2.cliente_id=o.cliente_id AND o2.tipo='recojo' AND o2.id>o.id AND o2.estado<>'anulada')")}
    prods = filas("SELECT p.id, p.producto, COALESCE(e.control,'cantidad') control FROM productos p JOIN iw_alm_productos e ON e.producto_id=p.id "
                  "WHERE e.activo=1 ORDER BY p.producto")
    onu = next((int(p["id"]) for p in prods if p["control"] == "serie" and "onu" in p["producto"].lower()), 0)
    alms = [a for a in k._almacenes() if a["tipo"] != "movil"]
    from .main import pagina
    return pagina(request, "rec_lista.html", titulo="Recojo de equipos", ver=ver, ords=out, est=EST, cuenta=cuenta, prods=prods, onu=onu,
                  alms=alms, dias=dias_suspendido(), marca=vc._puede(request, "ordenes") or vc._puede(request, "admin"),
                  ver_cli=_ver_clientes(request), validar=k._puede(request, "almacen/productos/nuevo"),
                  ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""))


@r.post(BASE + "/{oid:int}/validar")
async def validar(request: Request, oid: int):
    tablas()
    f = await request.form()
    k = _alm()
    volver = BASE
    alm = _num(f.get("almacen"))
    o = fila("SELECT * FROM iw_erp_ordenes WHERE id=:i AND tipo='recojo'", i=oid)
    if not o:
        return vc._ir(volver, error="La orden no existe")
    xs = [x for x in items(oid) if x["estado"] in ("recogido", "danado") and not x["validado"]]
    if not xs:
        return vc._ir(volver, error="No hay equipos por validar en esa orden")
    pr = {int(p["id"]): p for p in filas("SELECT p.id, COALESCE(e.control,'cantidad') control FROM productos p JOIN iw_alm_productos e ON e.producto_id=p.id")}
    lineas: dict[int, dict] = {}
    con_stock = []
    for x in xs:
        pid = _num(f.get(f"prod_{x['id']}"))
        if not pid:
            continue  # se valida sin entrar al stock (equipo que no se controla en almacén)
        p = pr.get(pid)
        if not p:
            return vc._ir(volver, error="Hay un producto que ya no existe")
        ln = lineas.setdefault(pid, {"pid": pid, "series": [], "cant": 0})
        if p["control"] == "serie":
            if not x["serie"]:
                return vc._ir(volver, error=f"«{x['descripcion']}» no tiene serie: elige un producto que no sea por serie o déjalo sin producto")
            ln["series"].append(x["serie"])
        elif p["control"] == "cantidad":
            ln["cant"] += 1
        else:
            return vc._ir(volver, error="Los productos por metros no se reciben por recojo")
        con_stock.append((x["id"], pid))
    op = vc._op(request)
    try:
        with engine.begin() as c:
            mid, num = 0, ""
            if lineas:
                if not alm:
                    raise k.Error("Elige a qué almacén entran los equipos")
                dan = [x["serie"] or x["descripcion"] for x in xs if x["estado"] == "danado"]
                mid, num = k.registrar(c, "ingreso", {"destino": alm, "motivo": "recojo", "documento": f"Recojo OT {oid}",
                                                      "referencia": (o["nombre"] or "")[:150], "ref_tipo": "recojo", "ref_id": oid,
                                                      "cliente": int(o["cliente_id"] or 0),
                                                      "notas": ("Dañados: " + ", ".join(dan)) if dan else ""},
                                       [{k2: v for k2, v in ln.items() if (k2 != "series" or v) and (k2 != "cant" or v)} for ln in lineas.values()], op)
            for x in xs:
                pid = next((p for i, p in con_stock if i == x["id"]), 0)
                c.execute(text("UPDATE iw_recojo_items SET validado=NOW(), validado_por=:u, mov_id=:m, producto_id=IF(:p>0,:p,producto_id) WHERE id=:i"),
                          {"u": op, "m": mid if pid else 0, "p": pid, "i": x["id"]})
    except k.Error as e:
        return vc._ir(volver, error=str(e))
    from . import crud
    crud.log(int(o["cliente_id"] or 0), op, f"Recojo de equipos validado (OT {oid})" + (f": {num}" if num else ""))
    return vc._ir(volver, ok=f"Recojo de la orden Nº {oid} validado" + (f" · {num}" if num else ""))


@r.post(BASE + "/ajustes")
async def ajustes(request: Request):
    f = await request.form()
    try:
        d = max(0, min(365, int(str(f.get("dias") or "30"))))
    except ValueError:
        return vc._ir(BASE, error="Pon un número de días")
    with engine.begin() as c:
        _set_cfg(c, "dias_susp", str(d))
    barrido_fondo()
    return vc._ir(BASE, ok=f"Se creará el recojo cuando el cliente lleve {d} días suspendido")


@r.post(BASE + "/crear")
async def crear(request: Request):
    """Crear a mano el recojo de un cliente (Nº o DNI)."""
    f = await request.form()
    cli = " ".join(str(f.get("cliente") or "").split())
    u = fila("SELECT id FROM usuarios WHERE id=:i OR cedula=:c ORDER BY id=:i DESC LIMIT 1", i=int(cli) if cli.isdigit() else 0, c=cli) if cli else None
    if not u:
        return vc._ir(BASE + "?ver=abiertas", error=f"No encuentro al cliente «{cli}»")
    if valor("SELECT COUNT(*) FROM iw_erp_ordenes WHERE cliente_id=:c AND tipo='recojo' AND estado IN ('pendiente','asignada','en_curso')", c=u["id"]):
        return vc._ir(BASE + "?ver=abiertas", error="Ese cliente ya tiene un recojo abierto")
    with engine.begin() as c:
        oid = _crear_orden(c, int(u["id"]), " ".join(str(f.get("motivo") or "pedido de oficina").split())[:150])
        c.execute(text("UPDATE iw_erp_ordenes SET creado_por=:u WHERE id=:i"), {"u": vc._op(request), "i": oid})
    return vc._ir(BASE + "?ver=abiertas", ok=f"Orden de recojo Nº {oid} creada: asígnala en Órdenes de trabajo")


def a_json(x) -> str:
    return json.dumps(x, default=str)


# ---------------------------------------------------------------- seguimiento simple (Julio 18/12): recogido o no, desde reportes y alertas
def sembrar_anio() -> int:
    """Una sola vez: los retirados de este año y los suspendidos de este año con más de 3 meses, que quedaron sin orden
    cuando se sembró el seguimiento, reciben su orden de recojo para empezar a recoger."""
    if cfg("sembrado_anio") == "si":
        return 0
    n = 0
    with engine.begin() as c:
        xs = c.execute(text(
            "SELECT u.id, u.estado FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id JOIN iw_recojo_seg s ON s.cliente_id=u.id AND s.orden_id<=0 "
            "WHERE (u.estado='RETIRADO' AND YEAR(a.fecha_retirado)=YEAR(CURDATE())) OR (u.estado='SUSPENDIDO' AND YEAR(a.fecha_suspendido)=YEAR(CURDATE()) "
            "AND a.fecha_suspendido<=DATE_SUB(CURDATE(), INTERVAL 3 MONTH))")).mappings().all()
        for x in xs:
            cid = int(x["id"])
            if c.execute(text("SELECT COUNT(*) FROM iw_erp_ordenes WHERE cliente_id=:c AND tipo='recojo'"), {"c": cid}).scalar():
                continue
            oid = _crear_orden(c, cid, "se retiró" if x["estado"] == "RETIRADO" else "lleva más de 3 meses suspendido")
            c.execute(text("UPDATE iw_recojo_seg SET orden_id=:o WHERE cliente_id=:c"), {"o": oid or -3, "c": cid})
            n += 1 if oid else 0
        _set_cfg(c, "sembrado_anio", "si")
        if not cfg("dias_susp"):
            _set_cfg(c, "dias_susp", "90")
    return n


def estado_equipos(cids: list[int]) -> dict[int, dict]:
    """Por cliente, su último recojo: «pend» (orden abierta, sin recoger), «ok» (recogido), «no» (no lo entregó)."""
    if not cids:
        return {}
    tablas()
    out: dict[int, dict] = {}
    lst = ",".join(str(int(i)) for i in cids)
    for x in filas("SELECT o.id, o.cliente_id, o.estado, o.cerrado, SUM(i.estado IN ('recogido','danado')) rec, SUM(i.estado='no_entrego') noe "
                   "FROM iw_erp_ordenes o LEFT JOIN iw_recojo_items i ON i.orden_id=o.id "
                   f"WHERE o.tipo='recojo' AND o.estado<>'anulada' AND o.cliente_id IN ({lst}) GROUP BY o.id ORDER BY o.id"):
        abierta = x["estado"] in ("pendiente", "asignada", "en_curso")
        e = "pend" if abierta else ("ok" if int(x["rec"] or 0) else "no")
        out[int(x["cliente_id"])] = {"e": e, "oid": int(x["id"]), "fecha": x["cerrado"]}
    return out


def marcar_cliente(cid: int, estado: str, op: int, nota: str = "") -> int:
    """Marca todos los equipos del cliente como recogidos o no entregados y cierra su orden de recojo (la crea si no tiene)."""
    tablas()
    od.tablas()
    if estado not in ("recogido", "no_entrego"):
        raise ValueError("Estado no válido")
    with engine.begin() as c:
        oid = c.execute(text("SELECT id FROM iw_erp_ordenes WHERE cliente_id=:c AND tipo='recojo' AND estado IN ('pendiente','asignada','en_curso') "
                             "ORDER BY id DESC LIMIT 1"), {"c": cid}).scalar()
        if not oid:
            oid = _crear_orden(c, cid, "marcado desde oficina")
            if not oid:
                raise ValueError("No encuentro al cliente")
        _prefill(c, int(oid), cid)
        c.execute(text("UPDATE iw_recojo_items SET estado=:e, marcado=NOW() WHERE orden_id=:o AND estado='pendiente' AND validado IS NULL"),
                  {"e": estado, "o": oid})
        txt = ("Equipos recogidos" if estado == "recogido" else "El cliente no entregó los equipos") + (f": {nota}" if nota else "") + " (marcado desde oficina)"
        c.execute(text("UPDATE iw_erp_ordenes SET estado='cerrada', cerrado=NOW(), cerrado_por=:u, nota_cierre=:n WHERE id=:o"),
                  {"u": op, "n": txt[:500], "o": oid})
        c.execute(text("INSERT INTO iw_recojo_seg (cliente_id, estado, desde, orden_id) SELECT id, estado, NOW(), :o FROM usuarios WHERE id=:c "
                       "AND estado IN ('RETIRADO','SUSPENDIDO') ON DUPLICATE KEY UPDATE orden_id=:o"), {"o": oid, "c": cid})
    from . import crud
    crud.log(cid, op, f"Recojo de equipos (OT {oid}): {txt}")
    return int(oid)


@r.post(BASE + "/cliente/{cid:int}/marcar")
async def marcar(request: Request, cid: int):
    f = await request.form()
    volver = str(f.get("volver") or BASE + "?ver=abiertas")
    if not volver.startswith("/"):
        volver = BASE
    e = str(f.get("estado") or "")
    try:
        oid = marcar_cliente(cid, e, vc._op(request), " ".join(str(f.get("nota") or "").split())[:200])
    except ValueError as ex:
        return vc._ir(volver, error=str(ex))
    return vc._ir(volver, ok=(f"Cliente {cid}: equipo recogido. Pasa a Almacén › Recojos por validar para reingresarlo (OT {oid})" if e == "recogido"
                               else f"Cliente {cid}: marcado como «no entregó el equipo» (OT {oid})"))


# ---------------------------------------------------------------- reprogramar: el técnico no pudo recoger (Julio 18/12)
MOTIVOS = ["Cliente ausente", "No contesta / no abre", "Pidió otra fecha", "Dirección no ubicada", "No quiere devolver por ahora", "Otro"]


def intentos(oids: list[int]) -> dict[int, list[dict]]:
    if not oids:
        return {}
    tablas()
    out: dict[int, list[dict]] = {}
    for x in filas("SELECT i.*, t.nombre ntec FROM iw_recojo_intentos i LEFT JOIN iw_crm_personal t ON t.id=i.tecnico_id "
                   f"WHERE i.orden_id IN ({','.join(str(int(o)) for o in oids)}) ORDER BY i.id"):
        out.setdefault(int(x["orden_id"]), []).append(dict(x))
    return out


@r.post("/erp/recojo/{oid:int}/reprogramar")
async def reprogramar(request: Request, oid: int):
    """El técnico no pudo recoger: deja el motivo (y una fecha si el cliente la pidió); la orden vuelve a coordinación para reprogramarla."""
    tablas()
    f = await request.form()
    volver = "/erp/tecnico"
    try:
        o = od._mia(request, oid)
        if o["tipo"] != "recojo" or o["estado"] not in ("asignada", "en_curso"):
            raise ValueError("Esta orden no se puede reprogramar")
        mot = " ".join(str(f.get("motivo") or "").split())[:80]
        det = " ".join(str(f.get("detalle") or "").split())[:170]
        if not mot:
            raise ValueError("Elige por qué no se pudo recoger")
        prop = None
        if f.get("propuesta"):
            try:
                prop = datetime.strptime(str(f.get("propuesta")), "%Y-%m-%d").date()
            except ValueError:
                prop = None
        texto = mot + (f": {det}" if det else "")
        with engine.begin() as c:
            c.execute(text("INSERT INTO iw_recojo_intentos (orden_id, fecha, tecnico_id, motivo, propuesta) VALUES (:o,NOW(),:t,:m,:p)"),
                      {"o": oid, "t": int(o["tecnico_id"] or 0), "m": texto, "p": prop})
            c.execute(text("UPDATE iw_erp_ordenes SET estado='pendiente', fecha_prog=:p WHERE id=:o"), {"o": oid, "p": prop})
        od._a_tarea(oid)
        from . import crud
        crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Recojo Nº {oid} no realizado: {texto}" + (f" · el cliente pidió el {prop:%d/%m/%Y}" if prop else "")
                 + " · vuelve a coordinación para reprogramar")
    except ValueError as e:
        return vc._ir(f"/erp/recojo/{oid}", error=str(e))
    return vc._ir(volver, ok=f"Recojo Nº {oid} devuelto a coordinación para reprogramar")


def vendedores_de(cids: list[int]) -> dict[int, str]:
    """Quién le vendió a cada cliente (su última venta instalada), para que ayude a contactarlo."""
    if not cids:
        return {}
    lst = ",".join(str(int(c)) for c in cids)
    out = {int(x["cliente_id"]): x["nombre"] for x in filas(
        "SELECT v.cliente_id, p.nombre FROM iw_erp_ventas v JOIN iw_crm_personal p ON p.id=v.vendedor_id "
        f"WHERE v.id IN (SELECT MAX(id) FROM iw_erp_ventas WHERE cliente_id IN ({lst}) GROUP BY cliente_id)")}
    # clientes de antes del ERP: el campo «Vendedor» de MikroWISP (DNI o nombre escrito a mano, con sus equivalencias)
    falta = [c for c in cids if int(c) not in out]
    if falta:
        from . import vendedores
        m = vendedores.mapa()
        por_dni = {(x["dni"] or "").strip(): x["nombre"] for x in filas("SELECT dni, nombre FROM iw_crm_personal WHERE dni IS NOT NULL AND dni<>''")}
        for x in filas(f"SELECT id, Vendedor FROM usuarios WHERE id IN ({','.join(str(int(c)) for c in falta)}) AND Vendedor IS NOT NULL AND Vendedor<>''"):
            v = str(x["Vendedor"]).strip()
            d = vendedores.resolver(v, m)
            nom = por_dni.get(d) or por_dni.get(v) or ("Oficina" if v.lower() == "oficina" else (v if not v.isdigit() else f"DNI {v}"))
            out[int(x["id"])] = nom
    return out


def _ver_clientes(request) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, "clientes/usuarios/menu")


@r.post(BASE + "/cliente/{cid:int}/retomar")
async def retomar(request: Request, cid: int):
    """Se marcó «No lo entregó» y se quiere volver a intentar: se abre un nuevo recojo pendiente para asignar."""
    tablas()
    od.tablas()
    f = await request.form()
    volver = str(f.get("volver") or BASE + "?ver=no_devueltos")
    if not volver.startswith("/"):
        volver = BASE
    with engine.begin() as c:
        if c.execute(text("SELECT COUNT(*) FROM iw_erp_ordenes WHERE cliente_id=:c AND tipo='recojo' AND estado IN ('pendiente','asignada','en_curso')"),
                     {"c": cid}).scalar():
            return vc._ir(volver, error="Ese cliente ya tiene un recojo en curso")
        oid = _crear_orden(c, cid, "se retoma: antes no entregó el equipo")
        if not oid:
            return vc._ir(volver, error="No encuentro al cliente")
        c.execute(text("UPDATE iw_erp_ordenes SET creado_por=:u WHERE id=:i"), {"u": vc._op(request), "i": oid})
        c.execute(text("UPDATE iw_recojo_seg SET orden_id=:o WHERE cliente_id=:c"), {"o": oid, "c": cid})
    from . import crud
    crud.log(cid, vc._op(request), f"Recojo de equipos retomado: nueva orden Nº {oid}")
    return vc._ir(volver, ok=f"Recojo retomado: orden Nº {oid} en «En curso» para asignar")
