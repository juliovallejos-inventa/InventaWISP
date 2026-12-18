"""ERP › Finanzas internas (Julio 18/12/2026): solo el admin o quien tenga el permiso «Finanzas internas».

- Préstamos bancarios, letras y leasing: monto recibido, total a pagar, cronograma de cuotas (cuál va, cuántas quedan,
  cuánto se pagó y cuánto falta). Cada cuota se puede ajustar al cronograma real del banco.
- Proveedores por pagar: facturas o compromisos con su vencimiento.
- Pagos fijos recurrentes: alquileres, servicios, etc. (monto, día de pago y frecuencia); cada periodo se marca pagado.
- Préstamos y adelantos al personal: se registran en Pagos al personal (ya se descuentan solos); aquí se ven las fechas
  de descuento.
- Agenda de pagos: todo lo que vence, con alertas de vencidos y por vencer (7 días).
"""
import calendar
from datetime import date, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/erp/finanzas"
TIPOS_PR = {"prestamo": "Préstamo bancario", "letras": "Letras", "leasing": "Leasing", "tarjeta": "Tarjeta / línea de crédito", "otro": "Otro"}
FRECS = {1: "Mensual", 2: "Bimestral", 3: "Trimestral", 6: "Semestral", 12: "Anual"}
AVISO_DIAS = 7


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_fin_prestamos (id INT AUTO_INCREMENT PRIMARY KEY, tipo VARCHAR(10) NOT NULL DEFAULT 'prestamo', "
            "entidad VARCHAR(100) NOT NULL, descripcion VARCHAR(200) NOT NULL DEFAULT '', numero VARCHAR(60) NOT NULL DEFAULT '', "
            "monto DECIMAL(12,2) NOT NULL DEFAULT 0, total DECIMAL(12,2) NOT NULL DEFAULT 0, n_cuotas INT NOT NULL DEFAULT 1, "
            "desembolso DATE NULL, tasa VARCHAR(30) NOT NULL DEFAULT '', notas TEXT, estado VARCHAR(10) NOT NULL DEFAULT 'activo', "
            "creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_fin_cuotas (id INT AUTO_INCREMENT PRIMARY KEY, prestamo_id INT NOT NULL, numero INT NOT NULL, "
            "vence DATE NOT NULL, monto DECIMAL(12,2) NOT NULL, pagado DATE NULL, monto_pagado DECIMAL(12,2) NULL, operacion VARCHAR(60) NOT NULL DEFAULT '', "
            "pagado_por INT NOT NULL DEFAULT 0, KEY k_p (prestamo_id), KEY k_v (vence)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_fin_cxp (id INT AUTO_INCREMENT PRIMARY KEY, proveedor_id INT NOT NULL DEFAULT 0, proveedor VARCHAR(150) NOT NULL DEFAULT '', "
            "documento VARCHAR(60) NOT NULL DEFAULT '', concepto VARCHAR(200) NOT NULL DEFAULT '', emision DATE NULL, vence DATE NOT NULL, "
            "monto DECIMAL(12,2) NOT NULL, pagado DATE NULL, monto_pagado DECIMAL(12,2) NULL, operacion VARCHAR(60) NOT NULL DEFAULT '', "
            "anulado DATETIME NULL, creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, pagado_por INT NOT NULL DEFAULT 0, "
            "KEY k_v (vence)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_fin_fijos (id INT AUTO_INCREMENT PRIMARY KEY, concepto VARCHAR(150) NOT NULL, beneficiario VARCHAR(150) NOT NULL DEFAULT '', "
            "monto DECIMAL(12,2) NOT NULL, dia TINYINT NOT NULL DEFAULT 1, cada INT NOT NULL DEFAULT 1, inicio DATE NOT NULL, fin DATE NULL, "
            "cuenta VARCHAR(100) NOT NULL DEFAULT '', notas TEXT, activo TINYINT NOT NULL DEFAULT 1, creado_por INT NOT NULL DEFAULT 0, "
            "creado DATETIME DEFAULT CURRENT_TIMESTAMP) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_fin_fijos_pagos (id INT AUTO_INCREMENT PRIMARY KEY, fijo_id INT NOT NULL, vence DATE NOT NULL, "
            "pagado DATE NOT NULL, monto DECIMAL(12,2) NOT NULL, operacion VARCHAR(60) NOT NULL DEFAULT '', pagado_por INT NOT NULL DEFAULT 0, "
            "UNIQUE KEY u (fijo_id, vence)) DEFAULT CHARSET=utf8mb4"))
        # categoría de los pagos fijos (para agrupar y ordenar)
        if not c.execute(text("SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='iw_fin_fijos' "
                              "AND COLUMN_NAME='categoria'")).scalar():
            c.execute(text("ALTER TABLE iw_fin_fijos ADD COLUMN categoria VARCHAR(60) NOT NULL DEFAULT '' AFTER beneficiario"))


# ---------------------------------------------------------------- utilidades
def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), base=BASE, **ctx)


def _ir(url, ok="", error=""):
    _CACHE["v"] = None
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


def _op(request) -> int:
    return int((getattr(request.state, "op", None) or {}).get("id") or 0)


def _num(v, d=0.0) -> float:
    try:
        return round(float(str(v).replace(",", "").strip() or d), 2)
    except ValueError:
        return d


def _fecha(v) -> date | None:
    try:
        return datetime.strptime(str(v or "").strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _txt(v, n=200) -> str:
    return " ".join(str(v or "").split())[:n]


def _sumar_meses(d: date, n: int, dia: int | None = None) -> date:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(dia or d.day, calendar.monthrange(y, m)[1]))


def _alerta(vence: date, hoy: date) -> str:
    return "vencido" if vence < hoy else "pronto" if vence <= hoy + timedelta(days=AVISO_DIAS) else ""


def _puede(request, permiso: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(getattr(request.state, "op", None), "crm/tesoreria/" + permiso)


# ---------------------------------------------------------------- agenda (lo que hay que pagar)
def _ocurrencias(f: dict, desde: date, hasta: date) -> list[date]:
    """Fechas de pago de un pago fijo entre dos fechas."""
    out, k = [], 0
    ini = f["inicio"]
    while k < 600:
        d = _sumar_meses(date(ini.year, ini.month, 1), k * int(f["cada"] or 1), int(f["dia"] or 1))
        k += 1
        if d < ini:
            continue
        if d > hasta or (f["fin"] and d > f["fin"]):
            break
        if d >= desde:
            out.append(d)
    return out


def agenda(hasta_dias: int = 60) -> list[dict]:
    """Todo lo pendiente hasta dentro de `hasta_dias` (y todo lo vencido), ordenado por fecha."""
    tablas()
    hoy = date.today()
    hasta = hoy + timedelta(days=hasta_dias)
    items = []
    for x in filas("SELECT c.*, p.entidad, p.tipo, p.descripcion, p.n_cuotas FROM iw_fin_cuotas c JOIN iw_fin_prestamos p ON p.id=c.prestamo_id "
                   "WHERE p.estado='activo' AND c.pagado IS NULL AND c.vence<=:h ORDER BY c.vence", h=hasta):
        items.append({"clase": "cuota", "id": x["id"], "vence": x["vence"], "monto": float(x["monto"]), "icono": "fa-building-columns",
                      "titulo": f"{x['entidad']} · cuota {x['numero']} de {x['n_cuotas']}", "sub": TIPOS_PR.get(x["tipo"], "") + (f" · {x['descripcion']}" if x["descripcion"] else ""),
                      "url": f"{BASE}/prestamos/{x['prestamo_id']}"})
    for x in filas("SELECT x.*, COALESCE(NULLIF(x.proveedor,''), pv.proveedor) nprov FROM iw_fin_cxp x LEFT JOIN proveedores pv ON pv.id=x.proveedor_id "
                   "WHERE x.pagado IS NULL AND x.anulado IS NULL AND x.vence<=:h ORDER BY x.vence", h=hasta):
        items.append({"clase": "cxp", "id": x["id"], "vence": x["vence"], "monto": float(x["monto"]), "icono": "fa-truck",
                      "titulo": f"{x['nprov'] or 'Proveedor'}" + (f" · {x['documento']}" if x["documento"] else ""), "sub": x["concepto"],
                      "url": f"{BASE}/proveedores"})
    for f in filas("SELECT * FROM iw_fin_fijos WHERE activo=1"):
        pagados = {p["vence"] for p in filas("SELECT vence FROM iw_fin_fijos_pagos WHERE fijo_id=:f", f=f["id"])}
        for d in _ocurrencias(f, f["inicio"], hasta):
            if d not in pagados:
                items.append({"clase": "fijo", "id": f["id"], "periodo": d.isoformat(), "vence": d, "monto": float(f["monto"]), "icono": "fa-repeat",
                              "titulo": f["concepto"], "sub": (f["beneficiario"] or "") + f" · {FRECS.get(int(f['cada']), '')}", "url": f"{BASE}/fijos"})
    for x in items:
        x["alerta"] = _alerta(x["vence"], hoy)
    items.sort(key=lambda z: (z["vence"], z["titulo"]))
    return items


def descuentos_personal(meses: int = 2) -> list[dict]:
    """Cuotas de préstamos y adelantos al personal que se descuentan en las próximas quincenas/fines de mes."""
    try:
        from . import planilla
        planilla.tablas()
    except Exception:  # noqa: BLE001
        return []
    hoy = date.today()
    out = []
    for x in filas("SELECT cu.anio, cu.mes, cu.tipo, cu.monto, p.nombre, ad.nota, ad.fecha, ad.monto total FROM iw_pla_cuotas cu "
                   "JOIN iw_pla_adelantos ad ON ad.id=cu.adelanto_id JOIN iw_crm_personal p ON p.id=ad.personal_id "
                   "WHERE ad.estado='Activo' AND (cu.anio*12+cu.mes) BETWEEN :a AND :b ORDER BY cu.anio, cu.mes, cu.tipo, p.nombre",
                   a=hoy.year * 12 + hoy.month, b=hoy.year * 12 + hoy.month + meses):
        d = date(x["anio"], x["mes"], 15 if x["tipo"] == "Q" else calendar.monthrange(x["anio"], x["mes"])[1])
        if d < hoy:
            continue
        out.append({"fecha": d, "cuando": ("Quincena" if x["tipo"] == "Q" else "Fin de mes") + f" {d:%d/%m}", "nombre": x["nombre"],
                    "monto": float(x["monto"]), "nota": x["nota"], "total": float(x["total"])})
    return out


_CACHE = {"t": 0.0, "v": None}


def alertas() -> dict:
    """Para avisos: cuántos pagos vencidos y por vencer (7 días) hay (se recalcula cada 2 minutos)."""
    import time
    if _CACHE["v"] is not None and time.time() - _CACHE["t"] < 120:
        return _CACHE["v"]
    try:
        it = agenda(AVISO_DIAS)
    except Exception:  # noqa: BLE001
        return {"vencidos": 0, "pronto": 0}
    _CACHE["v"] = {"vencidos": sum(1 for x in it if x["alerta"] == "vencido"), "pronto": sum(1 for x in it if x["alerta"] == "pronto")}
    _CACHE["t"] = time.time()
    return _CACHE["v"]


@r.get(BASE)
def inicio(request: Request, dias: int = 60):
    tablas()
    hoy = date.today()
    items = agenda(dias)
    grupos = [("Vencido", [x for x in items if x["alerta"] == "vencido"]), ("Próximos 7 días", [x for x in items if x["alerta"] == "pronto"]),
              ("Más adelante", [x for x in items if not x["alerta"]])]
    deuda = filas("SELECT p.id, p.entidad, p.tipo, p.total, p.n_cuotas, SUM(c.pagado IS NOT NULL) pagadas, "
                  "SUM(IF(c.pagado IS NULL, c.monto, 0)) pendiente, SUM(COALESCE(c.monto_pagado,0)) pagado, MIN(IF(c.pagado IS NULL, c.vence, NULL)) prox "
                  "FROM iw_fin_prestamos p LEFT JOIN iw_fin_cuotas c ON c.prestamo_id=p.id WHERE p.estado='activo' GROUP BY p.id ORDER BY prox")
    fin_mes = date(hoy.year, hoy.month, calendar.monthrange(hoy.year, hoy.month)[1])
    kpi = {"deuda": sum(float(x["pendiente"] or 0) for x in deuda), "mes": sum(x["monto"] for x in items if x["vence"] <= fin_mes),
           "vencido": sum(x["monto"] for x in items if x["alerta"] == "vencido"), "n_vencido": len(grupos[0][1]), "n_pronto": len(grupos[1][1]),
           "cxp": float(valor("SELECT COALESCE(SUM(monto),0) FROM iw_fin_cxp WHERE pagado IS NULL AND anulado IS NULL") or 0)}
    return _pagina(request, "fin_agenda.html", titulo="Finanzas internas", tab="agenda", grupos=grupos, deuda=deuda, kpi=kpi, dias=dias,
                   personal=descuentos_personal(), hoy=hoy, tipos=TIPOS_PR, editar=_puede(request, "pagar"))


@r.post(BASE + "/pagar")
async def pagar(request: Request):
    f = await request.form()
    clase, iid = str(f.get("clase") or ""), int(_num(f.get("id")))
    fecha_p = _fecha(f.get("fecha")) or date.today()
    monto = _num(f.get("monto"))
    oper = _txt(f.get("operacion"), 60)
    volver = str(f.get("volver") or BASE)
    if not volver.startswith(BASE):
        volver = BASE
    if monto <= 0:
        return _ir(volver, error="Pon el monto pagado")
    op = _op(request)
    tablas()
    with engine.begin() as c:
        if clase == "cuota":
            n = c.execute(text("UPDATE iw_fin_cuotas SET pagado=:f, monto_pagado=:m, operacion=:o, pagado_por=:u WHERE id=:i AND pagado IS NULL"),
                          {"f": fecha_p, "m": monto, "o": oper, "u": op, "i": iid}).rowcount
            pid = c.execute(text("SELECT prestamo_id FROM iw_fin_cuotas WHERE id=:i"), {"i": iid}).scalar()
            if pid and not c.execute(text("SELECT COUNT(*) FROM iw_fin_cuotas WHERE prestamo_id=:p AND pagado IS NULL"), {"p": pid}).scalar():
                c.execute(text("UPDATE iw_fin_prestamos SET estado='cancelado' WHERE id=:p"), {"p": pid})
        elif clase == "cxp":
            n = c.execute(text("UPDATE iw_fin_cxp SET pagado=:f, monto_pagado=:m, operacion=:o, pagado_por=:u WHERE id=:i AND pagado IS NULL"),
                          {"f": fecha_p, "m": monto, "o": oper, "u": op, "i": iid}).rowcount
        elif clase == "fijo":
            per = _fecha(f.get("periodo"))
            if not per:
                return _ir(volver, error="Falta el periodo")
            n = c.execute(text("INSERT IGNORE INTO iw_fin_fijos_pagos (fijo_id, vence, pagado, monto, operacion, pagado_por) VALUES (:i,:v,:f,:m,:o,:u)"),
                          {"i": iid, "v": per, "f": fecha_p, "m": monto, "o": oper, "u": op}).rowcount
        else:
            return _ir(volver, error="Pago no válido")
    return _ir(volver, ok="Pago registrado" if n else "Ya estaba pagado")


@r.post(BASE + "/despagar")
async def despagar(request: Request):
    f = await request.form()
    clase, iid = str(f.get("clase") or ""), int(_num(f.get("id")))
    volver = str(f.get("volver") or BASE)
    if not volver.startswith(BASE):
        volver = BASE
    with engine.begin() as c:
        if clase == "cuota":
            c.execute(text("UPDATE iw_fin_cuotas SET pagado=NULL, monto_pagado=NULL, operacion='' WHERE id=:i"), {"i": iid})
            c.execute(text("UPDATE iw_fin_prestamos p JOIN iw_fin_cuotas c ON c.prestamo_id=p.id SET p.estado='activo' WHERE c.id=:i AND p.estado='cancelado'"), {"i": iid})
        elif clase == "cxp":
            c.execute(text("UPDATE iw_fin_cxp SET pagado=NULL, monto_pagado=NULL, operacion='' WHERE id=:i"), {"i": iid})
        elif clase == "fijo":
            c.execute(text("DELETE FROM iw_fin_fijos_pagos WHERE id=:i"), {"i": iid})
    return _ir(volver, ok="Pago deshecho")


# ---------------------------------------------------------------- préstamos bancarios
@r.get(BASE + "/prestamos")
def prestamos(request: Request, ver: str = "activo"):
    tablas()
    lista = [dict(x) for x in filas(
        "SELECT p.*, COUNT(c.id) cuotas, SUM(c.pagado IS NOT NULL) pagadas, SUM(IF(c.pagado IS NULL, c.monto, 0)) pendiente, "
        "SUM(COALESCE(c.monto_pagado,0)) pagado, MIN(IF(c.pagado IS NULL, c.vence, NULL)) prox, "
        "(SELECT c2.monto FROM iw_fin_cuotas c2 WHERE c2.prestamo_id=p.id AND c2.pagado IS NULL ORDER BY c2.vence LIMIT 1) prox_monto, "
        "(SELECT c2.numero FROM iw_fin_cuotas c2 WHERE c2.prestamo_id=p.id AND c2.pagado IS NULL ORDER BY c2.vence LIMIT 1) prox_n "
        "FROM iw_fin_prestamos p LEFT JOIN iw_fin_cuotas c ON c.prestamo_id=p.id " + ("WHERE p.estado=:e " if ver != "todos" else "") +
        "GROUP BY p.id ORDER BY p.estado, prox", e=ver)]
    hoy = date.today()
    for x in lista:
        x["alerta"] = _alerta(x["prox"], hoy) if x["prox"] else ""
        x["pct"] = round(int(x["pagadas"] or 0) * 100 / max(int(x["cuotas"] or 1), 1))
    return _pagina(request, "fin_prestamos.html", titulo="Préstamos bancarios", tab="prestamos", lista=lista, ver=ver, tipos=TIPOS_PR, hoy=hoy,
                   editar=_puede(request, "editar"))


@r.post(BASE + "/prestamos/nuevo")
async def prestamo_nuevo(request: Request):
    f = await request.form()
    tablas()
    n = max(1, min(600, int(_num(f.get("n_cuotas"), 1))))
    primera = _fecha(f.get("primera"))
    total, monto = _num(f.get("total")), _num(f.get("monto"))
    cuota = _num(f.get("cuota"))
    entidad = _txt(f.get("entidad"), 100)
    if not entidad or not primera:
        return _ir(BASE + "/prestamos", error="Pon la entidad y la fecha de la primera cuota")
    if not total and cuota:
        total = round(cuota * n, 2)
    if total <= 0:
        return _ir(BASE + "/prestamos", error="Pon el total a pagar o el monto de la cuota")
    cada = int(_num(f.get("cada"), 1)) if int(_num(f.get("cada"), 1)) in FRECS else 1
    base_c = cuota or round(total / n, 2)
    dia = int(_num(f.get("dia"), 0)) or primera.day  # día de pago de la 2.ª cuota en adelante
    with engine.begin() as c:
        pid = int(c.execute(text(
            "INSERT INTO iw_fin_prestamos (tipo, entidad, descripcion, numero, monto, total, n_cuotas, desembolso, tasa, notas, creado_por) "
            "VALUES (:t,:e,:d,:nu,:m,:tot,:n,:des,:ta,:no,:o)"),
            {"t": f.get("tipo") if f.get("tipo") in TIPOS_PR else "prestamo", "e": entidad, "d": _txt(f.get("descripcion")), "nu": _txt(f.get("numero"), 60),
             "m": monto, "tot": total, "n": n, "des": _fecha(f.get("desembolso")), "ta": _txt(f.get("tasa"), 30),
             "no": str(f.get("notas") or "")[:2000], "o": _op(request)}).lastrowid)
        acum = 0.0
        for i in range(n):
            m = base_c if i < n - 1 else round(total - acum, 2)  # la última ajusta los céntimos
            acum = round(acum + m, 2)
            c.execute(text("INSERT INTO iw_fin_cuotas (prestamo_id, numero, vence, monto) VALUES (:p,:n,:v,:m)"),
                      {"p": pid, "n": i + 1, "v": primera if i == 0 else _sumar_meses(primera, i * cada, dia), "m": m})
    return _ir(f"{BASE}/prestamos/{pid}", ok="Préstamo registrado: revisa que fechas y montos coincidan con el cronograma del banco")


@r.get(BASE + "/prestamos/{pid:int}")
def prestamo(request: Request, pid: int):
    tablas()
    p = fila("SELECT * FROM iw_fin_prestamos WHERE id=:i", i=pid)
    if not p:
        return _ir(BASE + "/prestamos", error="No existe")
    cuotas = [dict(x) for x in filas("SELECT c.*, l.nombre quien FROM iw_fin_cuotas c LEFT JOIN login l ON l.id=c.pagado_por WHERE c.prestamo_id=:p ORDER BY c.numero", p=pid)]
    hoy = date.today()
    for x in cuotas:
        x["alerta"] = "" if x["pagado"] else _alerta(x["vence"], hoy)
    res = {"pagadas": sum(1 for x in cuotas if x["pagado"]), "quedan": sum(1 for x in cuotas if not x["pagado"]),
           "pagado": sum(float(x["monto_pagado"] or 0) for x in cuotas), "pendiente": sum(float(x["monto"]) for x in cuotas if not x["pagado"]),
           "prox": next((x for x in cuotas if not x["pagado"]), None), "total_cron": sum(float(x["monto"]) for x in cuotas),
           "gracia": (cuotas[0]["vence"] - p["desembolso"]).days if cuotas and p["desembolso"] else None}
    return _pagina(request, "fin_prestamo.html", titulo=p["entidad"], tab="prestamos", p=p, cuotas=cuotas, res=res, tipos=TIPOS_PR, hoy=hoy,
                   editar=_puede(request, "editar"), pagar_ok=_puede(request, "pagar"))


@r.post(BASE + "/prestamos/{pid:int}")
async def prestamo_guardar(request: Request, pid: int):
    """Datos del préstamo y ajuste del cronograma (fecha y monto de cada cuota pendiente)."""
    f = await request.form()
    with engine.begin() as c:
        c.execute(text("UPDATE iw_fin_prestamos SET entidad=:e, descripcion=:d, numero=:nu, tasa=:ta, notas=:no WHERE id=:i"),
                  {"e": _txt(f.get("entidad"), 100) or "Entidad", "d": _txt(f.get("descripcion")), "nu": _txt(f.get("numero"), 60),
                   "ta": _txt(f.get("tasa"), 30), "no": str(f.get("notas") or "")[:2000], "i": pid})
        for k, v in f.items():
            if k.startswith("v_") and _fecha(v):
                c.execute(text("UPDATE iw_fin_cuotas SET vence=:v WHERE id=:i AND prestamo_id=:p AND pagado IS NULL"), {"v": _fecha(v), "i": int(k[2:]), "p": pid})
            elif k.startswith("m_") and _num(v) > 0:
                c.execute(text("UPDATE iw_fin_cuotas SET monto=:m WHERE id=:i AND prestamo_id=:p AND pagado IS NULL"), {"m": _num(v), "i": int(k[2:]), "p": pid})
        nd = int(_num(f.get("nuevo_dia"), 0))
        if 1 <= nd <= 31:  # el banco cambió el día de pago: mueve todas las cuotas pendientes a ese día
            for q in c.execute(text("SELECT id, vence FROM iw_fin_cuotas WHERE prestamo_id=:p AND pagado IS NULL"), {"p": pid}).mappings().all():
                v = q["vence"]
                c.execute(text("UPDATE iw_fin_cuotas SET vence=:v WHERE id=:i"), {"v": date(v.year, v.month, min(nd, calendar.monthrange(v.year, v.month)[1])), "i": q["id"]})
        c.execute(text("UPDATE iw_fin_prestamos SET total=(SELECT SUM(monto) FROM iw_fin_cuotas WHERE prestamo_id=:i) WHERE id=:i"), {"i": pid})
    return _ir(f"{BASE}/prestamos/{pid}", ok="Guardado")


@r.post(BASE + "/prestamos/{pid:int}/eliminar")
def prestamo_eliminar(pid: int):
    if valor("SELECT COUNT(*) FROM iw_fin_cuotas WHERE prestamo_id=:p AND pagado IS NOT NULL", p=pid):
        return _ir(f"{BASE}/prestamos/{pid}", error="Tiene cuotas pagadas: no se puede eliminar")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_fin_cuotas WHERE prestamo_id=:p"), {"p": pid})
        c.execute(text("DELETE FROM iw_fin_prestamos WHERE id=:p"), {"p": pid})
    return _ir(BASE + "/prestamos", ok="Préstamo eliminado")


# ---------------------------------------------------------------- proveedores por pagar
@r.get(BASE + "/proveedores")
def cxp(request: Request, ver: str = "pendientes"):
    tablas()
    cond = {"pendientes": "x.pagado IS NULL AND x.anulado IS NULL", "pagados": "x.pagado IS NOT NULL AND x.anulado IS NULL", "todos": "x.anulado IS NULL"}.get(ver, "1=1")
    lista = [dict(x) for x in filas("SELECT x.*, COALESCE(NULLIF(x.proveedor,''), pv.proveedor) nprov FROM iw_fin_cxp x LEFT JOIN proveedores pv ON pv.id=x.proveedor_id "
                                    f"WHERE {cond} ORDER BY x.pagado IS NOT NULL, x.vence" + (" DESC" if ver == "pagados" else "") + " LIMIT 500")]
    hoy = date.today()
    for x in lista:
        x["alerta"] = "" if x["pagado"] else _alerta(x["vence"], hoy)
    provs = filas("SELECT id, proveedor FROM proveedores ORDER BY proveedor")
    tot = sum(float(x["monto"]) for x in lista if not x["pagado"])
    return _pagina(request, "fin_cxp.html", titulo="Proveedores por pagar", tab="proveedores", lista=lista, provs=provs, ver=ver, tot=tot, hoy=hoy,
                   editar=_puede(request, "editar"), pagar_ok=_puede(request, "pagar"))


@r.post(BASE + "/proveedores/nuevo")
async def cxp_nuevo(request: Request):
    f = await request.form()
    tablas()
    vence, monto = _fecha(f.get("vence")), _num(f.get("monto"))
    pid = int(_num(f.get("proveedor_id")))
    nombre = _txt(f.get("proveedor"), 150)
    if not vence or monto <= 0 or not (pid or nombre):
        return _ir(BASE + "/proveedores", error="Pon proveedor, monto y fecha de vencimiento")
    n = max(1, min(60, int(_num(f.get("letras"), 1))))  # en varias letras/partes mensuales
    with engine.begin() as c:
        for i in range(n):
            parte = round(monto / n, 2) if i < n - 1 else round(monto - round(monto / n, 2) * (n - 1), 2)
            c.execute(text("INSERT INTO iw_fin_cxp (proveedor_id, proveedor, documento, concepto, emision, vence, monto, creado_por) "
                           "VALUES (:p,:pn,:d,:co,:e,:v,:m,:o)"),
                      {"p": pid, "pn": "" if pid else nombre, "d": _txt(f.get("documento"), 60) + (f" ({i + 1}/{n})" if n > 1 else ""),
                       "co": _txt(f.get("concepto")), "e": _fecha(f.get("emision")), "v": _sumar_meses(vence, i), "m": parte, "o": _op(request)})
    return _ir(BASE + "/proveedores", ok="Registrado")


@r.post(BASE + "/proveedores/{xid:int}/anular")
def cxp_anular(xid: int):
    with engine.begin() as c:
        c.execute(text("UPDATE iw_fin_cxp SET anulado=NOW() WHERE id=:i AND pagado IS NULL"), {"i": xid})
    return _ir(BASE + "/proveedores", ok="Anulado")


# ---------------------------------------------------------------- pagos fijos recurrentes
@r.get(BASE + "/fijos")
def fijos(request: Request, ver: str = "pendientes", agrupar: str = "beneficiario"):
    ver = ver if ver in ("pendientes", "pagados", "todos") else "pendientes"
    agrupar = agrupar if agrupar in ("beneficiario", "categoria") else ""  # por defecto agrupa por a quién se paga; «Sin agrupar» manda agrupar=no
    tablas()
    hoy = date.today()
    lista = []
    for f in filas("SELECT * FROM iw_fin_fijos ORDER BY activo DESC, dia, concepto"):
        f = dict(f)
        pagos = {p["vence"]: p for p in filas("SELECT * FROM iw_fin_fijos_pagos WHERE fijo_id=:f", f=f["id"])}
        # hasta 2 meses adelante (para pagar por adelantado). Pendientes: lo que falta pagar, incluidos vencidos antiguos;
        # Pagados: lo pagado del último año; Todos: del último año, pagado o no (y los vencidos más antiguos sin pagar)
        ini_mes = date(hoy.year, hoy.month, 1)
        hace_un_ano = _sumar_meses(ini_mes, -12)

        def _ve(d):
            if ver == "pendientes":
                return d not in pagos
            if ver == "pagados":
                return d in pagos and d >= hace_un_ano
            return d >= hace_un_ano or d not in pagos
        f["periodos"] = [{"vence": d, "pago": pagos.get(d), "alerta": "" if d in pagos else _alerta(d, hoy)}
                         for d in _ocurrencias(f, _sumar_meses(ini_mes, -24), _sumar_meses(hoy, 2)) if _ve(d)]
        if ver == "pagados":
            f["periodos"].reverse()
        f["proximo"] = None
        f["frec"] = FRECS.get(int(f["cada"]), "")
        lista.append(f)
    mensual = sum(float(f["monto"]) / int(f["cada"] or 1) for f in lista if f["activo"])
    # agrupar por a quién se paga o por categoría: grupos en orden alfabético, con subtotal mensual y lo que falta pagar
    grupos = []
    if agrupar:
        por = {}
        for f in lista:  # sin distinguir mayúsculas ni espacios: «laura» y «Laura » caen en el mismo grupo
            v = " ".join((f.get(agrupar) or "").split())
            por.setdefault(v.lower() or "~", (v or "(sin " + ("beneficiario" if agrupar == "beneficiario" else "categoría") + ")", []))[1].append(f)
        for k in sorted(por):
            nombre, g = por[k]
            grupos.append({"nombre": nombre, "lista": g, "mensual": sum(float(f["monto"]) / int(f["cada"] or 1) for f in g if f["activo"]),
                           "pendiente": sum(float(f["monto"]) for f in g if f["activo"] for p in f["periodos"]
                                            if not p["pago"] and p["vence"] <= hoy + timedelta(days=AVISO_DIAS))})
    else:
        grupos = [{"nombre": "", "lista": lista}]
    def _unicos(campo):  # valores ya usados (sin repetir por mayúsculas), para sugerirlos al escribir
        vistos = {}
        for f in lista:
            v = " ".join((f.get(campo) or "").split())
            if v:
                vistos.setdefault(v.lower(), v)
        return sorted(vistos.values(), key=str.lower)
    categorias, beneficiarios = _unicos("categoria"), _unicos("beneficiario")
    por_pagar = sum(float(f["monto"]) for f in lista if f["activo"] for p in f["periodos"] if not p["pago"] and p["vence"] <= hoy + timedelta(days=AVISO_DIAS))
    return _pagina(request, "fin_fijos.html", titulo="Pagos fijos", tab="fijos", lista=lista, frecs=FRECS, hoy=hoy, mensual=mensual, ver=ver, por_pagar=por_pagar, agrupar=agrupar, grupos=grupos,
                   categorias=categorias, beneficiarios=beneficiarios, aqui=request.url.path + (("?" + request.url.query) if request.url.query else ""),
                   editar=_puede(request, "editar"), pagar_ok=_puede(request, "pagar"))


@r.post(BASE + "/fijos/nuevo")
@r.post(BASE + "/fijos/{fid:int}")
async def fijo_guardar(request: Request, fid: int = 0):
    f = await request.form()
    tablas()
    d = {"c": _txt(f.get("concepto"), 150), "b": _txt(f.get("beneficiario"), 150), "cat": _txt(f.get("categoria"), 60), "m": _num(f.get("monto")),
         "di": max(1, min(31, int(_num(f.get("dia"), 1)))), "ca": int(_num(f.get("cada"), 1)) if int(_num(f.get("cada"), 1)) in FRECS else 1,
         "i": _fecha(f.get("inicio")) or date.today().replace(day=1), "fi": _fecha(f.get("fin")), "cu": _txt(f.get("cuenta"), 100),
         "n": str(f.get("notas") or "")[:2000], "a": 0 if fid and not f.get("activo") else 1}
    if not d["c"] or d["m"] <= 0:
        return _ir(BASE + "/fijos", error="Pon el concepto y el monto")
    # si ya existe el mismo beneficiario o categoría escrito distinto (mayúsculas, espacios), se usa como ya está, así agrupa junto
    for k, col in (("b", "beneficiario"), ("cat", "categoria")):
        d[k] = " ".join(d[k].split())
        if d[k]:
            ya = valor(f"SELECT {col} FROM iw_fin_fijos WHERE LOWER(TRIM({col}))=:v AND id<>:i LIMIT 1", v=d[k].lower(), i=fid)
            if ya:
                d[k] = " ".join(ya.split())
    with engine.begin() as c:
        if fid:
            c.execute(text("UPDATE iw_fin_fijos SET concepto=:c, beneficiario=:b, categoria=:cat, monto=:m, dia=:di, cada=:ca, inicio=:i, fin=:fi, cuenta=:cu, notas=:n, activo=:a "
                           "WHERE id=:id"), {**d, "id": fid})
        else:
            c.execute(text("INSERT INTO iw_fin_fijos (concepto, beneficiario, categoria, monto, dia, cada, inicio, fin, cuenta, notas, creado_por) "
                           "VALUES (:c,:b,:cat,:m,:di,:ca,:i,:fi,:cu,:n,:o)"), {**d, "o": _op(request)})
    return _ir(BASE + "/fijos", ok="Guardado")


@r.post(BASE + "/fijos/{fid:int}/eliminar")
def fijo_eliminar(fid: int):
    if valor("SELECT COUNT(*) FROM iw_fin_fijos_pagos WHERE fijo_id=:f", f=fid):
        with engine.begin() as c:
            c.execute(text("UPDATE iw_fin_fijos SET activo=0 WHERE id=:f"), {"f": fid})
        return _ir(BASE + "/fijos", ok="Tenía pagos: quedó desactivado")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_fin_fijos WHERE id=:f"), {"f": fid})
    return _ir(BASE + "/fijos", ok="Eliminado")
