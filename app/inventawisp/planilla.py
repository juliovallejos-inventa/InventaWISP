"""CRM › Pagos al personal: quincena y fin de mes, adelantos en cuotas, pagos individuales y archivo Telecrédito BCP.

Reemplaza la hoja de Excel de Julio:
- Depósito mensual = bruto − AFP/ONP (si tiene descuentos de ley) + combo. EsSalud es costo de la empresa, no se descuenta.
- Quincena = monto fijo de la ficha (0 = no cobra quincena). Fin de mes = depósito − quincena.
- Cada pago tiene lo que CORRESPONDE (base + bono − descuento) y lo que se PAGA (editable; sugerido = corresponde − cuota de
  adelanto). Lo pagado de menos queda como saldo a favor del trabajador y lo pagado de más (adelantos) como saldo en contra.
- Cuenta del trabajador: saldo = Σ lo que le corresponde − Σ todo lo que se le pagó (quincenas, fines de mes, adelantos y
  pagos sueltos). Así los saldos a favor se cruzan solos con los adelantos y todo cuadra con los pagos.
- Adelantos: se entrega un monto; si tiene saldo a favor se cruza primero y el resto se descuenta en cuotas que caen en
  quincenas o fines de mes elegidos (seguidos o salteados).
- Pagos individuales: se registran a mano (transferencia, efectivo, Yape…) y la línea queda fuera del archivo del banco.
- Archivo Telecrédito: «Planilla de Haberes» con la estructura BCP (cabecera 113 caracteres, pagos 195), validado.
Permisos: Ajustes › Gestión de personal › CRM › Pagos al personal (llaves crm/planilla/*).
"""
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import text

from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()
BASE = "/crm/pagos"
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
TIPOS = {"Q": "Quincena", "F": "Fin de mes"}
MEDIOS = ["Telecrédito", "Transferencia", "Efectivo", "Yape", "Plin", "Otro"]
D0 = Decimal("0.00")
_LISTO = False


def tablas():
    global _LISTO
    if _LISTO:
        return
    from . import crm
    crm.tablas()
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_pla_periodos (id INT AUTO_INCREMENT PRIMARY KEY, anio INT NOT NULL, mes INT NOT NULL, tipo CHAR(1) NOT NULL, "
                       "estado VARCHAR(10) NOT NULL DEFAULT 'abierto', fecha_pago DATE NULL, operacion VARCHAR(40) NOT NULL DEFAULT '', creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "creado_por INT NOT NULL DEFAULT 0, cerrado DATETIME NULL, UNIQUE KEY u (anio, mes, tipo))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_pla_lineas (id INT AUTO_INCREMENT PRIMARY KEY, periodo_id INT NOT NULL, personal_id INT NOT NULL, "
                       "base DECIMAL(10,2) NOT NULL DEFAULT 0, bono DECIMAL(10,2) NOT NULL DEFAULT 0, descuento DECIMAL(10,2) NOT NULL DEFAULT 0, "
                       "cuotas DECIMAL(10,2) NOT NULL DEFAULT 0, saldo_ant DECIMAL(10,2) NOT NULL DEFAULT 0, neto DECIMAL(10,2) NOT NULL DEFAULT 0, "
                       "nota VARCHAR(255) NOT NULL DEFAULT '', pago_id INT NULL, UNIQUE KEY u (periodo_id, personal_id), KEY p (personal_id))"))
        c.execute(text("ALTER TABLE iw_pla_lineas ADD COLUMN IF NOT EXISTS pagar DECIMAL(10,2) NULL"))  # NULL = lo sugerido
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_pla_adelantos (id INT AUTO_INCREMENT PRIMARY KEY, personal_id INT NOT NULL, fecha DATE NOT NULL, "
                       "monto DECIMAL(10,2) NOT NULL, nota VARCHAR(255) NOT NULL DEFAULT '', pago_id INT NULL, estado VARCHAR(10) NOT NULL DEFAULT 'Activo', "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP, creado_por INT NOT NULL DEFAULT 0, KEY p (personal_id))"))
        c.execute(text("ALTER TABLE iw_pla_adelantos ADD COLUMN IF NOT EXISTS cruzado DECIMAL(10,2) NOT NULL DEFAULT 0"))  # parte cubierta con saldo a favor
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_pla_cuotas (id INT AUTO_INCREMENT PRIMARY KEY, adelanto_id INT NOT NULL, anio INT NOT NULL, mes INT NOT NULL, "
                       "tipo CHAR(1) NOT NULL, monto DECIMAL(10,2) NOT NULL, KEY a (adelanto_id), KEY t (anio, mes, tipo))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_pla_pagos (id INT AUTO_INCREMENT PRIMARY KEY, personal_id INT NOT NULL, fecha DATE NOT NULL, "
                       "monto DECIMAL(10,2) NOT NULL, concepto VARCHAR(20) NOT NULL, periodo_id INT NULL, medio VARCHAR(20) NOT NULL DEFAULT '', "
                       "operacion VARCHAR(40) NOT NULL DEFAULT '', nota VARCHAR(255) NOT NULL DEFAULT '', anulado DATETIME NULL, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "creado_por INT NOT NULL DEFAULT 0, KEY p (personal_id), KEY f (fecha))"))
    _LISTO = True


# ---------------------------------------------------------------- utilidades
def _pagina(request, nombre, **ctx):
    from .main import pagina
    tablas()
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


def _op(request) -> int:
    return int(request.state.op["id"])


def _puede(request, p: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, "crm/planilla/" + p)


def _vm(request) -> bool:
    """¿Puede ver montos y sueldos?"""
    return _puede(request, "montos")


def _dec(v) -> Decimal:
    try:
        return Decimal(str(v if v not in (None, "") else "0").replace(",", "").strip()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ValueError(f"Monto no válido: {v}") from None


def _ajuste(k, d=""):
    return valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c="pla_" + k) or d


def _orden(anio, mes, tipo) -> int:
    return anio * 100 + mes * 2 + (1 if tipo == "F" else 0)


def _anterior(anio, mes, tipo):
    if tipo == "F":
        return anio, mes, "Q"
    return (anio - 1, 12, "F") if mes == 1 else (anio, mes - 1, "F")


def _nombre_periodo(anio, mes, tipo) -> str:
    return f"{TIPOS[tipo]} {MESES[mes]} {anio}"


def deposito(p: dict) -> Decimal:
    bruto = Decimal(p["bruto"] or 0)
    afp = (bruto * Decimal(p["afp_pct"] or 0) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if p["descuentos_ley"] else D0
    return bruto - afp + Decimal(p["combo"] or 0)


def _personal_con_sueldo():
    return filas("SELECT p.*, t.nombre tipo FROM iw_crm_personal p LEFT JOIN iw_crm_personal_tipos t ON t.id=p.tipo_id "
                 "WHERE p.interno=0 AND p.activo=1 AND p.bruto > 0 ORDER BY p.area, p.nombre")


def _cuenta_abono(p: dict):
    """(tipo de cuenta BCP, número, problema) para el archivo de haberes."""
    banco = (p.get("banco") or "").upper()
    num = "".join(ch for ch in (p.get("cuenta_numero") or "") if ch.isdigit())
    cci = "".join(ch for ch in (p.get("cci") or "") if ch.isdigit())
    if banco == "BCP" and num:
        if len(num) not in (13, 14):
            return "", "", f"la cuenta BCP debe tener 13 o 14 dígitos (tiene {len(num)})"
        return ("C" if (p.get("cuenta_tipo") or "") == "Corriente" else "A"), num, ""
    if cci:
        if len(cci) != 20:
            return "", "", "el CCI debe tener 20 dígitos"
        return "B", cci, ""
    return "", "", "sin cuenta BCP ni CCI en su ficha"


# ---------------------------------------------------------------- cálculo de un periodo
def recalcular(pid_periodo: int, solo_persona: int = 0) -> int:
    """Recalcula base, cuotas de adelanto y saldo anterior de las líneas (conserva bono, descuento y nota)."""
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid_periodo)
    if not per or per["estado"] != "abierto":
        return 0
    a, m, t = int(per["anio"]), int(per["mes"]), per["tipo"]
    orden = _orden(a, m, t)
    n = 0
    lineas = filas("SELECT l.*, p.bruto, p.afp_pct, p.descuentos_ley, p.combo, p.quincena FROM iw_pla_lineas l JOIN iw_crm_personal p ON p.id=l.personal_id "
                   "WHERE l.periodo_id=:i" + (" AND l.personal_id=:pp" if solo_persona else ""), i=pid_periodo, pp=solo_persona)
    with engine.begin() as c:
        for x in lineas:
            if x["pago_id"]:
                continue  # ya pagado de forma individual: no se toca
            q = Decimal(x["quincena"] or 0)
            base = q if t == "Q" else deposito(x) - q
            cuotas = Decimal(valor("SELECT COALESCE(SUM(cu.monto),0) FROM iw_pla_cuotas cu JOIN iw_pla_adelantos ad ON ad.id=cu.adelanto_id "
                                   "WHERE ad.personal_id=:p AND ad.estado='Activo' AND cu.anio=:a AND cu.mes=:m AND cu.tipo=:t",
                                   p=x["personal_id"], a=a, m=m, t=t) or 0)
            saldo = D0  # los saldos ya no se arrastran al pago siguiente: quedan en la cuenta del trabajador
            neto = base + Decimal(x["bono"]) - Decimal(x["descuento"]) - cuotas  # sugerido a pagar
            c.execute(text("UPDATE iw_pla_lineas SET base=:b, cuotas=:c, saldo_ant=:s, neto=:n WHERE id=:i"),
                      {"b": base, "c": cuotas, "s": saldo, "n": neto, "i": x["id"]})
            n += 1
    return n


def _periodo(anio, mes, tipo, crear=False, op=0):
    per = fila("SELECT * FROM iw_pla_periodos WHERE anio=:a AND mes=:m AND tipo=:t", a=anio, m=mes, t=tipo)
    if per or not crear:
        return per
    with engine.begin() as c:
        pid = c.execute(text("INSERT INTO iw_pla_periodos (anio, mes, tipo, creado_por) VALUES (:a, :m, :t, :o)"), {"a": anio, "m": mes, "t": tipo, "o": op}).lastrowid
        for p in _personal_con_sueldo():
            if tipo == "Q" and not Decimal(p["quincena"] or 0):
                continue  # no cobra quincena
            c.execute(text("INSERT INTO iw_pla_lineas (periodo_id, personal_id) VALUES (:pe, :p)"), {"pe": pid, "p": p["id"]})
    recalcular(pid)
    return fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)


def _lineas(pid_periodo: int):
    xs = filas("SELECT l.*, p.nombre, p.dni, p.area, p.banco, p.cuenta_numero, p.cuenta_tipo, p.cci, p.descuentos_ley, p.bruto, p.quincena, p.combo, p.afp_pct, "
               "pg.fecha pago_fecha, pg.medio pago_medio, pg.operacion pago_operacion, pg.monto pago_monto FROM iw_pla_lineas l "
               "JOIN iw_crm_personal p ON p.id=l.personal_id LEFT JOIN iw_pla_pagos pg ON pg.id=l.pago_id AND pg.anulado IS NULL "
               "WHERE l.periodo_id=:i ORDER BY p.area='' , p.area, p.nombre", i=pid_periodo)
    for x in xs:
        x["corresponde"] = Decimal(x["base"]) + Decimal(x["bono"]) - Decimal(x["descuento"])
        x["sugerido"] = max(Decimal(x["neto"]), D0)
        x["a_pagar"] = Decimal(x["pagar"]) if x["pagar"] is not None else x["sugerido"]
        if x["pago_id"]:
            x["a_pagar"] = Decimal(x["pago_monto"] or 0)
        x["dif"] = x["sugerido"] - x["a_pagar"]  # > 0: se pagó de menos (queda a favor del trabajador)
        tc, num, prob = _cuenta_abono(x)
        x["cta_tipo"], x["cta_num"], x["cta_prob"] = tc, num, prob
        x["deposito"] = deposito(x)
    return xs


# ---------------------------------------------------------------- cuenta del trabajador (saldos)
def movimientos(pid: int) -> list[dict]:
    """Lo que le corresponde (+) y lo que se le pagó (−) en orden; saldo > 0 = a favor del trabajador."""
    mov = []
    for x in filas("SELECT l.*, pe.anio, pe.mes, pe.tipo, pe.estado FROM iw_pla_lineas l JOIN iw_pla_periodos pe ON pe.id=l.periodo_id "
                   "WHERE l.personal_id=:p AND (pe.estado='pagado' OR l.pago_id IS NOT NULL)", p=pid):
        corr = Decimal(x["base"]) + Decimal(x["bono"]) - Decimal(x["descuento"])
        mov.append({"orden": _orden(int(x["anio"]), int(x["mes"]), x["tipo"]), "fecha": None, "tipo": "corresponde",
                    "detalle": _nombre_periodo(int(x["anio"]), int(x["mes"]), x["tipo"]) + (f" · bono {x['bono']}" if Decimal(x["bono"]) else "")
                    + (f" · {x['nota']}" if x["nota"] else ""), "corresponde": corr, "pagado": D0, "estado": x["estado"]})
    for g in filas("SELECT pg.*, pe.anio, pe.mes, pe.tipo, ad.cruzado FROM iw_pla_pagos pg LEFT JOIN iw_pla_periodos pe ON pe.id=pg.periodo_id "
                   "LEFT JOIN iw_pla_adelantos ad ON ad.pago_id=pg.id WHERE pg.personal_id=:p AND pg.anulado IS NULL", p=pid):
        o = _orden(int(g["anio"]), int(g["mes"]), g["tipo"]) if g["anio"] else _orden(g["fecha"].year, g["fecha"].month, "Q" if g["fecha"].day <= 15 else "F")
        mov.append({"orden": o, "fecha": g["fecha"], "tipo": "pago", "detalle": f"{g['concepto']} · {g['medio']}" + (f" op. {g['operacion']}" if g["operacion"] else "")
                    + (f" · {g['nota']}" if g["nota"] else "")
                    + (f" · S/ {g['cruzado']} cruzado con saldo a favor, S/ {Decimal(g['monto']) - Decimal(g['cruzado'])} en cuotas" if g["cruzado"] and Decimal(g["cruzado"]) else ""),
                    "corresponde": D0, "pagado": Decimal(g["monto"]), "estado": ""})
    mov.sort(key=lambda m: (m["orden"], 0 if m["tipo"] == "corresponde" else 1, m["fecha"] or date.min))
    saldo = D0
    for m in mov:
        saldo += m["corresponde"] - m["pagado"]
        m["saldo"] = saldo
    return mov


def saldos(hasta_orden: int | None = None, proyectar: dict | None = None, periodos: tuple = ()) -> dict:
    """{personal_id: saldo}. Con hasta_orden solo cuenta lo que corresponde y lo pagado de quincenas/fines de mes hasta ese
    periodo (los adelantos y pagos sueltos siempre cuentan); `proyectar` resta lo que se va a pagar ({personal_id: monto})."""
    ORD = "(pe.anio*100+pe.mes*2+IF(pe.tipo='F',1,0))"
    out = {}
    # solo cuenta lo ya liquidado (periodo pagado o línea pagada aparte) y, para la hoja, los periodos que se proyectan
    extra = (" OR pe.id IN (" + ",".join(str(int(i)) for i in periodos) + ")") if periodos else ""
    c1 = f" AND (pe.estado='pagado' OR l.pago_id IS NOT NULL{extra})" + ("" if hasta_orden is None else f" AND {ORD} <= :o")
    for x in filas(f"SELECT l.personal_id, SUM(l.base+l.bono-l.descuento) c FROM iw_pla_lineas l JOIN iw_pla_periodos pe ON pe.id=l.periodo_id "
                   f"WHERE 1=1{c1} GROUP BY l.personal_id", o=hasta_orden):
        out[int(x["personal_id"])] = Decimal(x["c"] or 0)
    fin = None
    if hasta_orden is not None:  # pagos sueltos y adelantos: hasta el último día de ese mes
        a_, m_ = hasta_orden // 100, (hasta_orden % 100) // 2
        fin = (date(a_, m_, 28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    c2 = "" if hasta_orden is None else f" AND ((pg.periodo_id IS NULL AND pg.fecha <= :fin) OR {ORD} <= :o)"
    for x in filas(f"SELECT pg.personal_id, SUM(pg.monto) m FROM iw_pla_pagos pg LEFT JOIN iw_pla_periodos pe ON pe.id=pg.periodo_id "
                   f"WHERE pg.anulado IS NULL{c2} GROUP BY pg.personal_id", o=hasta_orden, fin=fin):
        out[int(x["personal_id"])] = out.get(int(x["personal_id"]), D0) - Decimal(x["m"] or 0)
    for k, v in (proyectar or {}).items():
        out[k] = out.get(k, D0) - v
    return out


# ---------------------------------------------------------------- hoja del mes (como el Excel: una fila por persona)
@r.get(BASE)
def hoja(request: Request, anio: int = 0, mes: int = 0):
    tablas()
    hoy = date.today()
    anio = anio if 2020 <= anio <= 2100 else hoy.year
    mes = mes if 1 <= mes <= 12 else hoy.month
    pq, pf = _periodo(anio, mes, "Q"), _periodo(anio, mes, "F")
    lq = {int(x["personal_id"]): x for x in (_lineas(pq["id"]) if pq else [])}
    lf = {int(x["personal_id"]): x for x in (_lineas(pf["id"]) if pf else [])}
    ids = list(dict.fromkeys(list(lf) + list(lq)))
    lista_ids = ",".join(str(int(i)) for i in ids) or "0"
    pers = {int(p["id"]): p for p in filas("SELECT p.*, t.nombre tipo_nombre FROM iw_crm_personal p LEFT JOIN iw_crm_personal_tipos t ON t.id=p.tipo_id "
                                           f"WHERE p.id IN ({lista_ids})")}
    # saldo de cada uno al terminar este mes, contando como pagado lo que dice la hoja
    proy = {}
    for L in (lq, lf):
        for k, x in L.items():
            if not x["pago_id"]:
                proy[k] = proy.get(k, D0) + x["a_pagar"]
    sal = saldos(_orden(anio, mes, "F"), proy, tuple(x["id"] for x in (pq, pf) if x))
    filas_ = []
    for k in ids:
        p = pers.get(k)
        if not p:
            continue
        bruto = Decimal(p["bruto"] or 0)
        afp = (bruto * Decimal(p["afp_pct"] or 0) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if p["descuentos_ley"] else D0
        ess = (bruto * Decimal(p["essalud_pct"] or 0) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if p["descuentos_ley"] else D0
        tc, num, prob = _cuenta_abono(p)
        filas_.append({"p": p, "q": lq.get(k), "f": lf.get(k), "afp": afp, "essalud": ess, "en_cuenta": bruto - afp, "costo": bruto + ess,
                       "deposito": deposito(p), "saldo": sal.get(k, D0), "cta_prob": prob, "cta_num": num, "cta_tipo": tc})
    filas_.sort(key=lambda f: ((f["p"]["area"] or "~"), f["p"]["nombre"]))
    tot = lambda L, campo: sum((x[campo] for x in L.values()), D0)  # noqa: E731
    sin_sueldo = valor("SELECT COUNT(*) FROM iw_crm_personal WHERE interno=0 AND activo=1 AND bruto<=0") or 0
    ant = date(anio, mes, 1) - timedelta(days=1)
    sig = (date(anio, mes, 28) + timedelta(days=4)).replace(day=1)
    info = {}
    for t, per, L in (("Q", pq, lq), ("F", pf, lf)):
        if per:
            info[t] = {"per": per, "total": sum((x["a_pagar"] for x in L.values() if not x["pago_id"]), D0),
                       "aparte": sum((x["a_pagar"] for x in L.values() if x["pago_id"] and x["pago_medio"] != "Telecrédito"), D0),
                       "banco": sum((x["a_pagar"] for x in L.values() if x["pago_id"] and x["pago_medio"] == "Telecrédito"), D0),
                       "problemas": [x["nombre"] for x in L.values() if not x["pago_id"] and x["a_pagar"] > 0 and x["cta_prob"]]}
    return _pagina(request, "pla_hoja.html", anio=anio, mes=mes, meses=MESES, filas=filas_, pq=pq, pf=pf, info=info, ant=ant, sig=sig, base=BASE,
                   sin_sueldo=sin_sueldo, puede=lambda p: _puede(request, p), medios=MEDIOS, hoy=hoy, tabs=_tabs(request), vm=_vm(request),
                   tot={"bruto": sum((Decimal(f["p"]["bruto"] or 0) for f in filas_), D0), "costo": sum((f["costo"] for f in filas_), D0),
                        "deposito": sum((f["deposito"] for f in filas_), D0), "q": tot(lq, "a_pagar"), "f": tot(lf, "a_pagar"),
                        "a_favor": sum((f["saldo"] for f in filas_ if f["saldo"] > 0), D0), "en_contra": sum((f["saldo"] for f in filas_ if f["saldo"] < 0), D0)})


@r.post(BASE + "/mes/generar")
async def mes_generar(request: Request):
    f = await request.form()
    a, m = int(f.get("anio")), int(f.get("mes"))
    hechos = []
    for t in ("Q", "F"):
        if not _periodo(a, m, t):
            per = _periodo(a, m, t, crear=True, op=_op(request))
            hechos.append(f"{TIPOS[t].lower()} ({valor('SELECT COUNT(*) FROM iw_pla_lineas WHERE periodo_id=:i', i=per['id'])})")
    if not hechos:
        return _ir(f"{BASE}?anio={a}&mes={m}", error="Este mes ya está generado")
    crud.log(0, _op(request), f"CRM Pagos: generado {MESES[m]} {a}: {', '.join(hechos)}")
    return _ir(f"{BASE}?anio={a}&mes={m}", ok=f"{MESES[m]} {a} generado: " + ", ".join(hechos))


@r.post(BASE + "/mes/guardar")
async def mes_guardar(request: Request):
    """Guarda los montos a pagar (quincena y fin de mes), bonos y notas de la hoja."""
    f = await request.form()
    a, m = int(f.get("anio")), int(f.get("mes"))
    url = f"{BASE}?anio={a}&mes={m}"
    vm = _vm(request)
    try:
        with engine.begin() as c:
            for x in filas("SELECT l.id, pe.tipo FROM iw_pla_lineas l JOIN iw_pla_periodos pe ON pe.id=l.periodo_id WHERE pe.anio=:a AND pe.mes=:m "
                           "AND pe.estado='abierto' AND l.pago_id IS NULL", a=a, m=m):
                i = x["id"]
                if vm and f"pagar_{i}" in f:
                    v = (f.get(f"pagar_{i}") or "").strip()
                    pv = _dec(v) if v != "" else None
                    if pv is not None and pv < 0:
                        raise ValueError("Los montos a pagar no pueden ser negativos")
                    c.execute(text("UPDATE iw_pla_lineas SET pagar=:p WHERE id=:i"), {"p": pv, "i": i})
                if not vm and f"nota_{i}" in f:
                    c.execute(text("UPDATE iw_pla_lineas SET nota=:n WHERE id=:i"), {"n": (f.get(f"nota_{i}") or "").strip()[:255], "i": i})
                elif f"bono_{i}" in f:
                    c.execute(text("UPDATE iw_pla_lineas SET bono=:b, descuento=:d, nota=:n WHERE id=:i"),
                              {"b": _dec(f.get(f"bono_{i}")), "d": _dec(f.get(f"desc_{i}")), "n": (f.get(f"nota_{i}") or "").strip()[:255], "i": i})
    except ValueError as e:
        return _ir(url, error=str(e))
    for t in ("Q", "F"):
        per = _periodo(a, m, t)
        if per:
            recalcular(per["id"])
            if per["estado"] == "abierto":  # lo que quedó igual a lo sugerido vuelve a seguir el cálculo (cuotas, bonos)
                with engine.begin() as c:
                    c.execute(text("UPDATE iw_pla_lineas SET pagar=NULL WHERE periodo_id=:i AND pago_id IS NULL AND pagar=GREATEST(neto,0)"), {"i": per["id"]})
    return _ir(url, ok="Cambios guardados")


@r.get(BASE + "/cuenta/{pid:int}")
def cuenta(request: Request, pid: int):
    tablas()
    p = fila("SELECT * FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
    if not p:
        return _ir(BASE + "/saldos", error="Persona no encontrada")
    mov = movimientos(pid)
    return _pagina(request, "pla_cuenta.html", p=p, mov=mov, saldo=mov[-1]["saldo"] if mov else D0, base=BASE, tabs=_tabs(request),
                   tot_c=sum((x["corresponde"] for x in mov), D0), tot_p=sum((x["pagado"] for x in mov), D0), puede=lambda q: _puede(request, q))


@r.get(BASE + "/saldos")
def saldos_lista(request: Request, todos: int = 0):
    tablas()
    s = saldos()
    lista = filas("SELECT id, nombre, dni, area FROM iw_crm_personal WHERE interno=0 ORDER BY nombre")
    for x in lista:
        x["saldo"] = s.get(int(x["id"]), D0)
        x["nombre_h"] = f'<a href="{BASE}/cuenta/{x["id"]}"><b>{x["nombre"]}</b></a>'
        x["estado_h"] = ('<span class="lbl" style="background:#00acac">A favor del trabajador</span>' if x["saldo"] > 0 else
                         '<span class="lbl" style="background:#ff5b57">Debe (adelanto)</span>' if x["saldo"] < 0 else '<span class="lbl" style="background:#8a96a3">Al día</span>')
    if not todos:
        lista = [x for x in lista if x["saldo"] != 0]
    filtros = f'<label style="font-size:12px"><input type="checkbox" name="todos" value="1" {"checked" if todos else ""} onchange="this.form.submit()"> Mostrar también los que están al día</label>'
    return _pagina(request, "lista.html", antes=_tabs(request), titulo="Saldos del personal", encabezado="Pagos al personal", miga="CRM / Pagos / Saldos",
                   pk="id", filas=lista, filtros=filtros, nota="Saldo = todo lo que le corresponde − todo lo que se le pagó (quincenas, fines de mes, adelantos y pagos sueltos). "
                   "A favor = se le debe; Debe = se le adelantó más de lo que lleva ganado.",
                   columnas=[("nombre_h", "Persona", "html"), ("dni", "DNI", ""), ("area", "Área", ""), ("saldo", "Saldo", "soles"), ("estado_h", "", "html")],
                   acciones=[{"url": BASE + "/cuenta/{id}", "titulo": "Ver cuenta", "icono": "fa-solid fa-book"}],
                   tarjetas=[{"titulo": "A favor del personal", "valor": f"S/ {sum((x['saldo'] for x in lista if x['saldo'] > 0), D0):,.2f}", "clase": "bg-teal",
                              "icono": "fa-solid fa-scale-balanced"},
                             {"titulo": "Adelantado (por descontar)", "valor": f"S/ {-sum((x['saldo'] for x in lista if x['saldo'] < 0), D0):,.2f}", "clase": "bg-indigo",
                              "icono": "fa-solid fa-hand-holding-dollar"}])


@r.post(BASE + "/periodo/generar")
async def periodo_generar(request: Request):
    f = await request.form()
    a, m, t = int(f.get("anio")), int(f.get("mes")), f.get("tipo")
    if t not in TIPOS:
        return _ir(BASE, error="Tipo no válido")
    if _periodo(a, m, t):
        return _ir(f"{BASE}?anio={a}&mes={m}", error="Ese pago ya existe")
    per = _periodo(a, m, t, crear=True, op=_op(request))
    n = valor("SELECT COUNT(*) FROM iw_pla_lineas WHERE periodo_id=:i", i=per["id"])
    crud.log(0, _op(request), f"CRM Pagos: generado {_nombre_periodo(a, m, t)} ({n} personas)")
    return _ir(f"{BASE}?anio={a}&mes={m}#{t}", ok=f"{_nombre_periodo(a, m, t)} generado con {n} persona(s)")


@r.post(BASE + "/periodo/{pid:int}/guardar")
async def periodo_guardar(request: Request, pid: int):
    """Guarda bonos, descuentos y notas de la hoja y recalcula."""
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)
    url = f"{BASE}?anio={per['anio']}&mes={per['mes']}#{per['tipo']}" if per else BASE
    if not per or per["estado"] != "abierto":
        return _ir(url, error="Este pago está cerrado: ábrelo para editar")
    f = await request.form()
    try:
        with engine.begin() as c:
            for x in filas("SELECT id FROM iw_pla_lineas WHERE periodo_id=:i AND pago_id IS NULL", i=pid):
                i = x["id"]
                if f"bono_{i}" not in f:
                    continue
                c.execute(text("UPDATE iw_pla_lineas SET bono=:b, descuento=:d, nota=:n WHERE id=:i"),
                          {"b": _dec(f.get(f"bono_{i}")), "d": _dec(f.get(f"desc_{i}")), "n": (f.get(f"nota_{i}") or "").strip()[:255], "i": i})
    except ValueError as e:
        return _ir(url, error=str(e))
    recalcular(pid)
    _siguiente_recalcular(per)
    return _ir(url, ok="Cambios guardados")


def _siguiente_recalcular(per):
    """Si este pago cambió, los pagos abiertos posteriores (que arrastran saldos negativos) se recalculan en orden."""
    o = _orden(int(per["anio"]), int(per["mes"]), per["tipo"])
    for x in filas("SELECT id FROM iw_pla_periodos WHERE estado='abierto' AND (anio*100+mes*2+IF(tipo='F',1,0)) > :o "
                   "ORDER BY anio, mes, tipo DESC", o=o):
        recalcular(x["id"])


@r.post(BASE + "/periodo/{pid:int}/recalcular")
def periodo_recalcular(request: Request, pid: int):
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)
    if not per:
        return _ir(BASE)
    url = f"{BASE}?anio={per['anio']}&mes={per['mes']}#{per['tipo']}"
    if per["estado"] != "abierto":
        return _ir(url, error="Este pago está cerrado")
    # agrega a quienes ahora tienen sueldo (o quincena) y no estaban
    with engine.begin() as c:
        ya = {int(x["personal_id"]) for x in filas("SELECT personal_id FROM iw_pla_lineas WHERE periodo_id=:i", i=pid)}
        for p in _personal_con_sueldo():
            if int(p["id"]) not in ya and (per["tipo"] == "F" or Decimal(p["quincena"] or 0)):
                c.execute(text("INSERT INTO iw_pla_lineas (periodo_id, personal_id) VALUES (:pe, :p)"), {"pe": pid, "p": p["id"]})
    n = recalcular(pid)
    _siguiente_recalcular(per)
    return _ir(url, ok=f"Recalculado con los datos actuales de las fichas ({n} línea(s))")


@r.post(BASE + "/linea/{lid:int}/quitar")
def linea_quitar(request: Request, lid: int):
    x = fila("SELECT l.*, pe.estado, pe.anio, pe.mes, pe.tipo FROM iw_pla_lineas l JOIN iw_pla_periodos pe ON pe.id=l.periodo_id WHERE l.id=:i", i=lid)
    if not x:
        return _ir(BASE)
    url = f"{BASE}?anio={x['anio']}&mes={x['mes']}#{x['tipo']}"
    if x["estado"] != "abierto" or x["pago_id"]:
        return _ir(url, error="No se puede quitar: el pago está cerrado o ya se pagó")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_pla_lineas WHERE id=:i"), {"i": lid})
    return _ir(url, ok="Persona quitada de este pago")


@r.post(BASE + "/periodo/{pid:int}/estado")
async def periodo_estado(request: Request, pid: int):
    f = await request.form()
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)
    if not per:
        return _ir(BASE)
    url = f"{BASE}?anio={per['anio']}&mes={per['mes']}#{per['tipo']}"
    accion = f.get("accion")
    if accion == "cerrar" and per["estado"] == "abierto":
        recalcular(pid)
        nuevo = "cerrado"
    elif accion == "abrir" and per["estado"] == "cerrado":
        nuevo = "abierto"
    elif accion == "eliminar" and per["estado"] == "abierto":
        if valor("SELECT COUNT(*) FROM iw_pla_lineas WHERE periodo_id=:i AND pago_id IS NOT NULL", i=pid):
            return _ir(url, error="Tiene pagos individuales registrados: anúlalos primero")
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_pla_lineas WHERE periodo_id=:i"), {"i": pid})
            c.execute(text("DELETE FROM iw_pla_periodos WHERE id=:i"), {"i": pid})
        crud.log(0, _op(request), f"CRM Pagos: eliminado {_nombre_periodo(per['anio'], per['mes'], per['tipo'])}")
        return _ir(f"{BASE}?anio={per['anio']}&mes={per['mes']}", ok="Pago eliminado")
    else:
        return _ir(url, error="Acción no válida")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_pla_periodos SET estado=:e, cerrado=IF(:e='cerrado', NOW(), NULL) WHERE id=:i"), {"e": nuevo, "i": pid})
    crud.log(0, _op(request), f"CRM Pagos: {_nombre_periodo(per['anio'], per['mes'], per['tipo'])} {nuevo}")
    return _ir(url, ok="Pago " + ("cerrado: listo para el archivo del banco" if nuevo == "cerrado" else "abierto para editar"))


@r.post(BASE + "/periodo/{pid:int}/pagado")
async def periodo_pagado(request: Request, pid: int):
    """Marca como pagadas (por Telecrédito) las líneas que no se pagaron de forma individual."""
    f = await request.form()
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)
    if not per:
        return _ir(BASE)
    url = f"{BASE}?anio={per['anio']}&mes={per['mes']}#{per['tipo']}"
    if per["estado"] != "cerrado":
        return _ir(url, error="Primero cierra el pago")
    try:
        fecha = date.fromisoformat((f.get("fecha") or "")[:10])
    except ValueError:
        return _ir(url, error="Indica la fecha del pago")
    oper = (f.get("operacion") or "").strip()[:40]
    with engine.begin() as c:
        for x in _lineas(pid):
            if x["pago_id"] or x["a_pagar"] <= 0:
                continue
            pg = c.execute(text("INSERT INTO iw_pla_pagos (personal_id, fecha, monto, concepto, periodo_id, medio, operacion, nota, creado_por) "
                                "VALUES (:p, :f, :m, :c, :pe, 'Telecrédito', :o, '', :u)"),
                           {"p": x["personal_id"], "f": fecha, "m": x["a_pagar"], "c": TIPOS[per["tipo"]], "pe": pid, "o": oper, "u": _op(request)}).lastrowid
            c.execute(text("UPDATE iw_pla_lineas SET pago_id=:g WHERE id=:i"), {"g": pg, "i": x["id"]})
        c.execute(text("UPDATE iw_pla_periodos SET estado='pagado', fecha_pago=:f, operacion=:o WHERE id=:i"), {"f": fecha, "o": oper, "i": pid})
    crud.log(0, _op(request), f"CRM Pagos: {_nombre_periodo(per['anio'], per['mes'], per['tipo'])} pagado por Telecrédito ({oper})")
    return _ir(url, ok="Pago registrado como pagado")


# ---------------------------------------------------------------- archivo Telecrédito (Planilla de Haberes, estructura BCP)
def _limpio(s: str, n: int) -> str:
    import re
    import unicodedata
    s = unicodedata.normalize("NFC", s or "")
    s = re.sub(r"[^a-zA-ZáéíóúÁÉÍÓÚñÑýÝ \-.()#/@&0-9]", " ", s)
    return " ".join(s.split())[:n].ljust(n)


def _checksum(cargo: str, abonos: list) -> int:
    """Total de control: cuenta de cargo y cuentas BCP sin sus 3 primeros dígitos, CCI sin sus 10 primeros."""
    tot = int(cargo[3:] or 0)
    for tipo, num in abonos:
        tot += int((num[10:] if tipo == "B" else num[3:]) or 0)
    return tot


def armar_archivo(pid: int, fecha_proceso: date, referencia: str):
    """(texto, lista de errores, lista de líneas incluidas)."""
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)
    errores = []
    cargo = "".join(ch for ch in _ajuste("cuenta_cargo") if ch.isdigit())
    if len(cargo) != 13:
        errores.append("Configura la cuenta de cargo de la empresa (13 dígitos) en Ajustes de pagos")
    if fecha_proceso < date.today():
        errores.append("La fecha de proceso debe ser hoy o posterior (regla del banco)")
    incl, vistos = [], {}
    for x in _lineas(pid):
        if x["pago_id"] or x["a_pagar"] <= 0:
            continue
        if x["cta_prob"]:
            errores.append(f"{x['nombre']}: {x['cta_prob']}")
            continue
        if not (x["dni"] or "").isdigit() or len(x["dni"]) != 8:
            errores.append(f"{x['nombre']}: el DNI debe tener 8 dígitos")
            continue
        if x["cta_num"] in vistos:
            errores.append(f"La cuenta {x['cta_num']} se repite en {vistos[x['cta_num']]} y {x['nombre']}")
            continue
        vistos[x["cta_num"]] = x["nombre"]
        incl.append(x)
    if not incl:
        errores.append("No hay montos por pagar en este archivo")
    if errores:
        return "", errores, incl
    total = sum((x["a_pagar"] for x in incl), D0)
    sub = (_ajuste("subtipo", "X") or "X")[:1]
    tcargo = (_ajuste("tipo_cargo", "C") or "C")[:1]
    ck = _checksum(cargo, [(x["cta_tipo"], x["cta_num"]) for x in incl])
    lineas = ["1" + f"{len(incl):06d}" + fecha_proceso.strftime("%Y%m%d") + sub + tcargo + "0001" + cargo.ljust(20)
              + f"{total:017.2f}" + _limpio(referencia, 40) + f"{ck:015d}"]
    for x in incl:
        lineas.append("2" + x["cta_tipo"] + x["cta_num"].ljust(20) + "1" + x["dni"].ljust(12) + "   " + _limpio(x["nombre"], 75)
                      + _limpio(referencia, 40) + _limpio(referencia, 20) + "0001" + f"{x['a_pagar']:017.2f}" + "1")
    for i, l in enumerate(lineas):
        if len(l) != (113 if i == 0 else 195):
            errores.append(f"Error interno de formato en la línea {i + 1} ({len(l)} caracteres)")
    return "\r\n".join(lineas) + "\r\n", errores, incl


@r.get(BASE + "/periodo/{pid:int}/archivo")
def archivo_previa(request: Request, pid: int, fecha: str = "", referencia: str = ""):
    if not _vm(request):
        return _ir(BASE, error="El archivo del banco lleva los montos: necesitas el permiso «Ver montos y sueldos»")
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)
    if not per:
        return _ir(BASE)
    try:
        fp = date.fromisoformat(fecha[:10]) if fecha else date.today()
    except ValueError:
        fp = date.today()
    ref = referencia or f"{'Quin' if per['tipo'] == 'Q' else 'Fin'} {MESES[per['mes']][:3]}{per['anio']}"
    txt, errores, incl = armar_archivo(pid, fp, ref)
    return _pagina(request, "pla_archivo.html", tabs=_tabs(request), puede=lambda p: _puede(request, p), per=per, nombre=_nombre_periodo(per["anio"], per["mes"], per["tipo"]), fecha=fp, referencia=ref,
                   errores=errores, incl=incl, total=sum((x["a_pagar"] for x in incl), D0), base=BASE, cargo=_ajuste("cuenta_cargo"),
                   individuales=filas("SELECT p.nombre, pg.monto, pg.medio FROM iw_pla_lineas l JOIN iw_crm_personal p ON p.id=l.personal_id "
                                      "JOIN iw_pla_pagos pg ON pg.id=l.pago_id WHERE l.periodo_id=:i", i=pid))


@r.get(BASE + "/periodo/{pid:int}/archivo.txt")
def archivo_descargar(request: Request, pid: int, fecha: str = "", referencia: str = ""):
    if not _vm(request):
        return _ir(BASE, error="El archivo del banco lleva los montos: necesitas el permiso «Ver montos y sueldos»")
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)
    try:
        fp = date.fromisoformat(fecha[:10])
    except ValueError:
        return _ir(f"{BASE}/periodo/{pid}/archivo", error="Fecha no válida")
    if not per or per["estado"] == "abierto":
        return _ir(f"{BASE}/periodo/{pid}/archivo", error="Cierra el pago antes de generar el archivo")
    txt, errores, incl = armar_archivo(pid, fp, referencia)
    if errores:
        return _ir(f"{BASE}/periodo/{pid}/archivo?fecha={fp}&referencia={quote(referencia)}", error="Corrige: " + "; ".join(errores[:3]))
    crud.log(0, _op(request), f"CRM Pagos: archivo Telecrédito {_nombre_periodo(per['anio'], per['mes'], per['tipo'])} ({len(incl)} abonos)")
    nombre = f"haberes_{per['anio']}{per['mes']:02d}_{'quincena' if per['tipo'] == 'Q' else 'finmes'}.txt"
    return Response(txt.encode("cp1252", "replace"), media_type="text/plain; charset=windows-1252",
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@r.get(BASE + "/periodo/{pid:int}/excel.csv")
def periodo_csv(request: Request, pid: int):
    import csv
    import io
    per = fila("SELECT * FROM iw_pla_periodos WHERE id=:i", i=pid)
    if not per:
        return _ir(BASE, error="Ese pago ya no existe")
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow([_nombre_periodo(per["anio"], per["mes"], per["tipo"]), f"estado: {per['estado']}"])
    w.writerow(["Área", "Nombre", "DNI", "Banco", "Cuenta", "CCI", "Base", "Bono", "Descuento", "Cuotas adelanto", "Saldo anterior", "Neto", "A pagar",
                "Pagado por", "Nota"])
    for x in _lineas(pid):
        w.writerow([x["area"], x["nombre"], x["dni"], x["banco"], x["cuenta_numero"], x["cci"], x["base"], x["bono"], x["descuento"], x["cuotas"],
                    x["saldo_ant"], x["neto"], x["a_pagar"], (x["pago_medio"] or "") if x["pago_id"] else "", x["nota"]])
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="pagos_{per["anio"]}{per["mes"]:02d}_{per["tipo"]}.csv"'})


# ---------------------------------------------------------------- pagos individuales
def _campos_pago(con_linea=False):
    return [Campo("personal_id", "Persona", "select", [("", "— Seleccionar —")] + [(str(x["id"]), x["nombre"]) for x in filas(
                "SELECT id, nombre FROM iw_crm_personal WHERE interno=0 ORDER BY activo DESC, nombre")], requerido=True),
            Campo("fecha", "Fecha del pago", "fecha", requerido=True), Campo("monto", "Monto", "numero", prefijo="S/.", requerido=True),
            Campo("concepto", "Concepto", "select", [(c, c) for c in ("Quincena", "Fin de mes", "Bono", "Otro")]),
            Campo("medio", "Medio", "select", [(m, m) for m in MEDIOS]), Campo("operacion", "Nº de operación"), Campo("nota", "Nota")]


@r.get(BASE + "/linea/{lid:int}/pagar")
def linea_pagar_form(request: Request, lid: int):
    x = fila("SELECT l.*, pe.anio, pe.mes, pe.tipo, p.nombre FROM iw_pla_lineas l JOIN iw_pla_periodos pe ON pe.id=l.periodo_id "
             "JOIN iw_crm_personal p ON p.id=l.personal_id WHERE l.id=:i", i=lid)
    if not x:
        return _ir(BASE)
    lx = next((y for y in _lineas(x["periodo_id"]) if y["id"] == lid), None)
    vm = _vm(request)
    v = {"personal_id": str(x["personal_id"]), "fecha": date.today().isoformat(), "monto": str(lx["a_pagar"] if lx else max(Decimal(x["neto"]), D0)) if vm else "",
         "concepto": TIPOS[x["tipo"]], "medio": "Transferencia"}
    campos = _campos_pago()
    if not vm:
        campos = [c for c in campos if c.nombre != "monto"]
    return _pagina(request, "form.html", titulo=f"Pago individual · {x['nombre']}", grupos=[("", campos)], valores=v, volver=BASE, boton="Registrar pago",
                   nota=f"{_nombre_periodo(x['anio'], x['mes'], x['tipo'])}: queda pagado y sale del archivo del banco.", dos_col=True, ancho=["nota"])


@r.post(BASE + "/linea/{lid:int}/pagar")
async def linea_pagar(request: Request, lid: int):
    x = fila("SELECT l.*, pe.anio, pe.mes, pe.tipo, pe.estado FROM iw_pla_lineas l JOIN iw_pla_periodos pe ON pe.id=l.periodo_id WHERE l.id=:i", i=lid)
    if not x:
        return _ir(BASE)
    url = f"{BASE}?anio={x['anio']}&mes={x['mes']}#{x['tipo']}"
    if x["pago_id"] or x["estado"] == "pagado":
        return _ir(url, error="Esta línea ya está pagada")
    f = await request.form()
    try:
        if _vm(request):
            monto = _dec(f.get("monto"))
        else:  # sin permiso de montos se paga lo que dice la hoja
            lx = next((y for y in _lineas(x["periodo_id"]) if y["id"] == lid), None)
            monto = lx["a_pagar"] if lx else D0
        if monto <= 0:
            raise ValueError("El monto debe ser mayor que cero")
        fecha = date.fromisoformat((f.get("fecha") or "")[:10])
    except ValueError as e:
        return _ir(f"{BASE}/linea/{lid}/pagar", error=str(e) if "monto" in str(e).lower() else "Revisa la fecha y el monto")
    with engine.begin() as c:
        pg = c.execute(text("INSERT INTO iw_pla_pagos (personal_id, fecha, monto, concepto, periodo_id, medio, operacion, nota, creado_por) "
                            "VALUES (:p, :f, :m, :c, :pe, :me, :o, :n, :u)"),
                       {"p": x["personal_id"], "f": fecha, "m": monto, "c": f.get("concepto") or TIPOS[x["tipo"]], "pe": x["periodo_id"],
                        "me": f.get("medio") or "", "o": (f.get("operacion") or "")[:40], "n": (f.get("nota") or "")[:255], "u": _op(request)}).lastrowid
        c.execute(text("UPDATE iw_pla_lineas SET pago_id=:g WHERE id=:i"), {"g": pg, "i": lid})
    crud.log(0, _op(request), f"CRM Pagos: pago individual S/ {monto} ({f.get('medio')}) línea #{lid}")
    return _ir(url, ok="Pago individual registrado")


@r.get(BASE + "/historial")
def historial(request: Request, persona: int = 0, desde: str = "", hasta: str = ""):
    tablas()
    hoy = date.today()
    try:
        d_ = date.fromisoformat(desde) if desde else hoy.replace(month=1, day=1)
        h_ = date.fromisoformat(hasta) if hasta else hoy
    except ValueError:
        d_, h_ = hoy.replace(month=1, day=1), hoy
    cond, p = ["pg.fecha BETWEEN :d AND :h"], {"d": d_, "h": h_}
    if persona:
        cond.append("pg.personal_id=:p"); p["p"] = persona
    lista = filas("SELECT pg.*, pe.nombre, pe.dni, l.username registro FROM iw_pla_pagos pg JOIN iw_crm_personal pe ON pe.id=pg.personal_id "
                  f"LEFT JOIN login l ON l.id=pg.creado_por WHERE {' AND '.join(cond)} ORDER BY pg.fecha DESC, pg.id DESC", **p)
    for x in lista:
        x["estado_h"] = '<span class="lbl" style="background:#ff5b57">Anulado</span>' if x["anulado"] else '<span class="lbl" style="background:#00acac">Pagado</span>'
    total = sum((Decimal(x["monto"]) for x in lista if not x["anulado"]), D0)
    vm = _vm(request)
    if not vm:
        for x in lista:
            x["monto"] = "•••"
    pers = "".join(f'<option value="{x["id"]}" {"selected" if x["id"] == persona else ""}>{x["nombre"]}</option>'
                   for x in filas("SELECT id, nombre FROM iw_crm_personal WHERE interno=0 ORDER BY nombre"))
    filtros = (f'<select class="f" name="persona"><option value="0">Todas las personas</option>{pers}</select>'
               f'<input class="f" type="date" name="desde" value="{d_}"><input class="f" type="date" name="hasta" value="{h_}">')
    acc = [{"post": BASE + "/pago/{id}/anular", "titulo": "Anular pago", "icono": "fa-solid fa-ban",
            "confirma": "¿Anular este pago? Si era de una quincena o fin de mes, la línea vuelve a quedar por pagar."}] if _puede(request, "pagos") else []
    return _pagina(request, "lista.html", antes=_tabs(request), titulo="Historial de pagos", encabezado="Pagos al personal", miga="CRM / Pagos / Historial",
                   pk="id", filas=lista, filtros=filtros, acciones=acc,
                   url_nuevo=BASE + "/pago/nuevo" if _puede(request, "pagos") else "", modal_tam="md",
                   columnas=[("fecha", "Fecha", "fecha"), ("nombre", "Persona", ""), ("dni", "DNI", ""), ("concepto", "Concepto", ""), ("medio", "Medio", ""),
                             ("operacion", "Operación", ""), ("monto", "Monto", "soles" if vm else ""), ("nota", "Nota", ""), ("registro", "Registró", ""),
                             ("estado_h", "Estado", "html")],
                   tarjetas=[{"titulo": "Pagado en el rango", "valor": f"S/ {total:,.2f}" if vm else "•••", "clase": "bg-teal", "icono": "fa-solid fa-money-bill-transfer"},
                             {"titulo": "Pagos", "valor": sum(1 for x in lista if not x["anulado"]), "clase": "bg-azul", "icono": "fa-solid fa-receipt"}])


@r.get(BASE + "/pago/nuevo")
def pago_nuevo_form(request: Request):
    return _pagina(request, "form.html", titulo="Registrar pago individual", grupos=[("", _campos_pago())],
                   valores={"fecha": date.today().isoformat(), "concepto": "Bono", "medio": "Transferencia"}, volver=BASE + "/historial", boton="Registrar pago",
                   dos_col=True, ancho=["nota"], nota="Para pagar una quincena o fin de mes ya generado, usa «Pagar aparte» en su línea de la hoja del mes.")


@r.post(BASE + "/pago/nuevo")
async def pago_nuevo(request: Request):
    f = await request.form()
    try:
        monto = _dec(f.get("monto"))
        if monto <= 0:
            raise ValueError("El monto debe ser mayor que cero")
        pid = int(f.get("personal_id") or 0)
        if not valor("SELECT COUNT(*) FROM iw_crm_personal WHERE id=:i", i=pid):
            raise ValueError("Elige la persona")
        fecha = date.fromisoformat((f.get("fecha") or "")[:10])
    except ValueError as e:
        return _ir(BASE + "/pago/nuevo", error=str(e))
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_pla_pagos (personal_id, fecha, monto, concepto, medio, operacion, nota, creado_por) VALUES (:p, :f, :m, :c, :me, :o, :n, :u)"),
                  {"p": pid, "f": fecha, "m": monto, "c": f.get("concepto") or "Otro", "me": f.get("medio") or "", "o": (f.get("operacion") or "")[:40],
                   "n": (f.get("nota") or "")[:255], "u": _op(request)})
    crud.log(0, _op(request), f"CRM Pagos: pago individual S/ {monto} a personal #{pid}")
    return _ir(BASE + "/historial", ok="Pago registrado")


@r.post(BASE + "/pago/{gid:int}/anular")
def pago_anular(request: Request, gid: int):
    g = fila("SELECT * FROM iw_pla_pagos WHERE id=:i AND anulado IS NULL", i=gid)
    if not g:
        return _ir(BASE + "/historial", error="Pago no encontrado o ya anulado")
    if valor("SELECT COUNT(*) FROM iw_pla_adelantos WHERE pago_id=:g AND estado='Activo'", g=gid):
        return _ir(BASE + "/historial", error="Es el desembolso de un adelanto: anula el adelanto")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_pla_pagos SET anulado=NOW() WHERE id=:i"), {"i": gid})
        c.execute(text("UPDATE iw_pla_lineas SET pago_id=NULL WHERE pago_id=:i"), {"i": gid})
        if g["periodo_id"]:
            c.execute(text("UPDATE iw_pla_periodos SET estado='cerrado' WHERE id=:p AND estado='pagado'"), {"p": g["periodo_id"]})
    crud.log(0, _op(request), f"CRM Pagos: pago #{gid} anulado (S/ {g['monto']})")
    return _ir(BASE + "/historial", ok="Pago anulado")


# ---------------------------------------------------------------- adelantos
@r.get(BASE + "/adelantos")
def adelantos(request: Request, estado: str = "Activo"):
    tablas()
    hoy = date.today()
    o_hoy = _orden(hoy.year, hoy.month, "Q" if hoy.day <= 15 else "F")
    lista = filas("SELECT ad.*, p.nombre, p.dni, COUNT(cu.id) n_cuotas, "
                  "COALESCE(SUM(CASE WHEN (cu.anio*100+cu.mes*2+IF(cu.tipo='F',1,0)) >= :o THEN cu.monto ELSE 0 END),0) pendiente, "
                  "GROUP_CONCAT(CONCAT(IF(cu.tipo='Q','Q ','F '), LPAD(cu.mes,2,'0'), '/', cu.anio, ': ', cu.monto) ORDER BY cu.anio, cu.mes, cu.tipo SEPARATOR ' · ') plan "
                  "FROM iw_pla_adelantos ad JOIN iw_crm_personal p ON p.id=ad.personal_id LEFT JOIN iw_pla_cuotas cu ON cu.adelanto_id=ad.id "
                  f"{'WHERE ad.estado=:e' if estado else ''} GROUP BY ad.id ORDER BY ad.fecha DESC", o=o_hoy, e=estado)
    for x in lista:
        x["estado_h"] = f'<span class="lbl" style="background:{"#00acac" if x["estado"] == "Activo" else "#8a96a3"}">{x["estado"]}</span>'
        x["plan"] = x["plan"] or ""
    vm = _vm(request)
    pend = sum((Decimal(x['pendiente']) for x in lista if x['estado'] == 'Activo'), D0)
    if not vm:
        for x in lista:
            x["monto"] = x["cruzado"] = x["pendiente"] = "•••"
            x["plan"] = " · ".join(t.split(":")[0] for t in x["plan"].split(" · ")) if x["plan"] else ""
    acc = [{"post": BASE + "/adelantos/{id}/anular", "titulo": "Anular adelanto", "icono": "fa-solid fa-ban",
            "confirma": "¿Anular el adelanto? Sus cuotas dejan de descontarse en los pagos abiertos."}] if _puede(request, "adelantos") else []
    filtros = '<select class="f" name="estado" onchange="this.form.submit()">' + "".join(
        f'<option value="{v}" {"selected" if v == estado else ""}>{t}</option>' for v, t in (("Activo", "Activos"), ("Anulado", "Anulados"), ("", "Todos"))) + "</select>"
    return _pagina(request, "lista.html", antes=_tabs(request), titulo="Adelantos y préstamos", encabezado="Pagos al personal", miga="CRM / Pagos / Adelantos",
                   pk="id", filas=lista, filtros=filtros, acciones=acc,
                   url_nuevo=BASE + "/adelantos/nuevo" if _puede(request, "adelantos") else "", sin_modal_nuevo=True,
                   columnas=[("fecha", "Fecha", "fecha"), ("nombre", "Persona", ""), ("monto", "Monto", "soles" if vm else ""), ("cruzado", "Cruzado c/ saldo", "soles" if vm else ""), ("n_cuotas", "Cuotas", "num"),
                             ("plan", "Plan de descuento (Q = quincena, F = fin de mes)", ""), ("pendiente", "Por descontar", "soles" if vm else ""), ("nota", "Nota", ""),
                             ("estado_h", "Estado", "html")],
                   tarjetas=[{"titulo": "Por descontar (activos)", "valor": f"S/ {pend:,.2f}" if vm else "•••",
                              "clase": "bg-indigo", "icono": "fa-solid fa-hand-holding-dollar"}])


@r.get(BASE + "/adelantos/nuevo")
def adelanto_form(request: Request, persona: int = 0):
    tablas()
    hoy = date.today()
    sig = []  # próximas 12 fechas de pago (quincena y fin de mes)
    a, m, t = hoy.year, hoy.month, ("Q" if hoy.day <= 15 else "F")
    for _ in range(12):
        cerrado = valor("SELECT estado FROM iw_pla_periodos WHERE anio=:a AND mes=:m AND tipo=:t", a=a, m=m, t=t) in ("cerrado", "pagado")
        sig.append({"k": f"{a}-{m:02d}-{t}", "t": _nombre_periodo(a, m, t), "cerrado": cerrado})
        a, m, t = (a, m, "F") if t == "Q" else ((a + 1, 1, "Q") if m == 12 else (a, m + 1, "Q"))
    pers = filas("SELECT id, nombre, quincena FROM iw_crm_personal WHERE interno=0 AND activo=1 ORDER BY nombre")
    s = saldos() if _vm(request) else {}
    for x in pers:
        x["saldo"] = max(s.get(int(x["id"]), D0), D0)
    return _pagina(request, "pla_adelanto.html", pers=pers, persona=persona, fechas=sig, hoy=hoy, base=BASE, medios=MEDIOS, tabs=_tabs(request))


@r.post(BASE + "/adelantos/nuevo")
async def adelanto_guardar(request: Request):
    f = await request.form()
    try:
        pid = int(f.get("personal_id") or 0)
        if not valor("SELECT COUNT(*) FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid):
            raise ValueError("Elige la persona")
        monto = _dec(f.get("monto"))
        if monto <= 0:
            raise ValueError("El monto debe ser mayor que cero")
        fecha = date.fromisoformat((f.get("fecha") or "")[:10])
        cuotas = []
        for k, v in zip(f.getlist("cuota_periodo"), f.getlist("cuota_monto")):
            if not k or not str(v).strip():
                continue
            a, m, t = k.split("-")
            cm = _dec(v)
            if cm <= 0:
                continue
            if valor("SELECT estado FROM iw_pla_periodos WHERE anio=:a AND mes=:m AND tipo=:t", a=int(a), m=int(m), t=t) in ("cerrado", "pagado"):
                raise ValueError(f"{_nombre_periodo(int(a), int(m), t)} ya está cerrado: elige otra fecha de descuento")
            cuotas.append((int(a), int(m), t, cm))
        cruzado = D0
        if f.get("cruzar") and _vm(request):
            cruzado = min(max(saldos().get(pid, D0), D0), monto)
            if cruzado <= 0:
                raise ValueError("Esta persona no tiene saldo a favor para cruzar")
        por_descontar = monto - cruzado
        if not cuotas and por_descontar > 0:
            raise ValueError("Indica al menos una cuota de descuento")
        if len({(a, m, t) for a, m, t, _ in cuotas}) != len(cuotas):
            raise ValueError("Hay dos cuotas en la misma quincena o fin de mes: júntalas en una")
        suma = sum((c[3] for c in cuotas), D0)
        if suma != por_descontar:
            raise ValueError(f"Las cuotas suman S/ {suma} y hay que descontar S/ {por_descontar}"
                             + (f" (S/ {monto} − S/ {cruzado} cruzado con su saldo a favor)" if cruzado else "") + ": deben ser iguales")
    except (ValueError, IndexError) as e:
        return _ir(BASE + "/adelantos/nuevo" + (f"?persona={f.get('personal_id')}" if (f.get("personal_id") or "").isdigit() else ""), error=str(e) or "Revisa los datos")
    with engine.begin() as c:
        # la entrega siempre queda como pago: así la cuenta del trabajador cuadra (cuotas y saldo cruzado la compensan)
        pg = c.execute(text("INSERT INTO iw_pla_pagos (personal_id, fecha, monto, concepto, medio, operacion, nota, creado_por) "
                                "VALUES (:p, :f, :m, 'Adelanto', :me, :o, :n, :u)"),
                       {"p": pid, "f": fecha, "m": monto, "me": f.get("medio") or "", "o": (f.get("operacion") or "")[:40],
                        "n": (f.get("nota") or "")[:255], "u": _op(request)}).lastrowid
        aid = c.execute(text("INSERT INTO iw_pla_adelantos (personal_id, fecha, monto, cruzado, nota, pago_id, creado_por) VALUES (:p, :f, :m, :cz, :n, :g, :u)"),
                        {"p": pid, "f": fecha, "m": monto, "cz": cruzado, "n": (f.get("nota") or "")[:255], "g": pg, "u": _op(request)}).lastrowid
        for a, m, t, cm in cuotas:
            c.execute(text("INSERT INTO iw_pla_cuotas (adelanto_id, anio, mes, tipo, monto) VALUES (:ad, :a, :m, :t, :mo)"),
                      {"ad": aid, "a": a, "m": m, "t": t, "mo": cm})
    # los pagos abiertos donde caen cuotas se recalculan
    for a, m, t, _ in cuotas:
        per = _periodo(a, m, t)
        if per:
            recalcular(per["id"])
            _siguiente_recalcular(per)
    crud.log(0, _op(request), f"CRM Pagos: adelanto S/ {monto} a personal #{pid} en {len(cuotas)} cuota(s)" + (f", S/ {cruzado} cruzado con saldo a favor" if cruzado else ""))
    return _ir(BASE + "/adelantos", ok=f"Adelanto registrado" + (f": S/ {cruzado} cruzado con su saldo a favor" if cruzado else "") + (f", {len(cuotas)} cuota(s)" if cuotas else ""))


@r.post(BASE + "/adelantos/{aid:int}/anular")
def adelanto_anular(request: Request, aid: int):
    ad = fila("SELECT * FROM iw_pla_adelantos WHERE id=:i AND estado='Activo'", i=aid)
    if not ad:
        return _ir(BASE + "/adelantos")
    aplicado = valor("SELECT COUNT(*) FROM iw_pla_cuotas cu JOIN iw_pla_periodos pe ON pe.anio=cu.anio AND pe.mes=cu.mes AND pe.tipo=cu.tipo "
                     "WHERE cu.adelanto_id=:a AND pe.estado<>'abierto'", a=aid)
    if aplicado:
        return _ir(BASE + "/adelantos", error="Ya se descontó en un pago cerrado: no se puede anular")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_pla_adelantos SET estado='Anulado' WHERE id=:i"), {"i": aid})
        if ad["pago_id"]:
            c.execute(text("UPDATE iw_pla_pagos SET anulado=NOW() WHERE id=:g"), {"g": ad["pago_id"]})
    for x in filas("SELECT DISTINCT pe.id, pe.anio, pe.mes, pe.tipo, pe.estado FROM iw_pla_cuotas cu JOIN iw_pla_periodos pe ON pe.anio=cu.anio "
                   "AND pe.mes=cu.mes AND pe.tipo=cu.tipo WHERE cu.adelanto_id=:a", a=aid):
        recalcular(x["id"])
        _siguiente_recalcular(x)
    crud.log(0, _op(request), f"CRM Pagos: adelanto #{aid} anulado")
    return _ir(BASE + "/adelantos", ok="Adelanto anulado")


# ---------------------------------------------------------------- ajustes del archivo
@r.get(BASE + "/ajustes")
def ajustes(request: Request):
    v = {k: _ajuste(k, d) for k, d in (("cuenta_cargo", ""), ("tipo_cargo", "C"), ("subtipo", "X"))}
    return _pagina(request, "form.html", titulo="Ajustes de pagos al personal", volver=BASE, boton="Guardar", valores=v, grupos=[("Cuenta de la empresa (Telecrédito BCP)", [
        Campo("cuenta_cargo", "Cuenta de cargo", requerido=True, placeholder="1941128883057", nota="Cuenta BCP de la empresa desde donde se paga: 13 dígitos"),
        Campo("tipo_cargo", "Tipo de cuenta de cargo", "select", [("C", "Corriente"), ("M", "Maestra")]),
        Campo("subtipo", "Subtipo de planilla de haberes", "select", [("X", "X - Quinta categoría"), ("4", "4 - Cuarta categoría"), ("Z", "Z - Otros inafectos"),
                                                                     ("O", "O - Otros afectos"), ("M", "M - Movilidad"), ("T", "T - Préstamos"),
                                                                     ("G", "G - Gratificación"), ("V", "V - Vacaciones")])])])


@r.post(BASE + "/ajustes")
async def ajustes_guardar(request: Request):
    f = await request.form()
    cta = "".join(ch for ch in (f.get("cuenta_cargo") or "") if ch.isdigit())
    if len(cta) != 13:
        return _ir(BASE + "/ajustes", error="La cuenta de cargo BCP debe tener 13 dígitos")
    with engine.begin() as c:
        for k, v in (("cuenta_cargo", cta), ("tipo_cargo", (f.get("tipo_cargo") or "C")[:1]), ("subtipo", (f.get("subtipo") or "X")[:1])):
            c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES (:c, :v)"), {"c": "pla_" + k, "v": v})
    crud.log(0, _op(request), "CRM Pagos: ajustes de la cuenta de cargo actualizados")
    return _ir(BASE, ok="Ajustes guardados")


def _tabs(request) -> str:
    ruta = request.url.path.rstrip("/")
    ts = [("", "Hoja del mes", "fa-solid fa-table", "menu"), ("/adelantos", "Adelantos", "fa-solid fa-hand-holding-dollar", "menu"),
          ("/saldos", "Saldos", "fa-solid fa-scale-balanced", "menu"), ("/historial", "Historial de pagos", "fa-solid fa-clock-rotate-left", "menu"),
          ("/ajustes", "Ajustes", "fa-solid fa-sliders", "ajustes")]
    out = []
    for u, n, i, p in ts:
        if _puede(request, p):
            on = ruta == BASE + u if not u else (ruta.startswith(BASE + u) or (u == "/saldos" and ruta.startswith(BASE + "/cuenta")))
            out.append(f'<a href="{BASE}{u}" class="{"on" if on else ""}"><i class="{i}"></i> {n}</a>')
    return '<div class="ptabs" style="margin-bottom:14px;flex-wrap:wrap">' + "".join(out) + "</div>"
