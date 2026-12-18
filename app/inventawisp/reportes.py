"""ERP › Reportes (Julio 18/12/2026). Permiso «Reportes» (crm/reportes): de inicio jefe de ventas, coordinador y admin.

1. Suspendidos y retirados por antigüedad: cuántos meses llevan (desde tblavisouser.fecha_suspendido / fecha_retirado),
   con su deuda, para cobranza y recojo.
2. Cobranza del mes: las facturas que vencen en el mes (día de pago) y, a la fecha de corte (vencimiento + días de gracia
   de cada cliente), cuántas no se pagaron; luego, día a día, cuántas se recuperaron y cuántas siguen sin pagar (y en qué
   estado está hoy ese cliente: activo, suspendido o retirado = prospecto de retiro / retirado).
"""
import csv
import io
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import Response

from .db import filas, valor

r = APIRouter()
BASE = "/erp/reportes"
MESES_TXT = ["", "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, **ctx)


def _puede(request, p: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(getattr(request.state, "op", None), "crm/reportes/" + p)


def _meses(desde, hoy: date) -> int:
    if not desde:
        return -1
    d = desde.date() if isinstance(desde, datetime) else desde
    m = (hoy.year - d.year) * 12 + hoy.month - d.month - (1 if hoy.day < d.day else 0)
    return max(0, m)


# ---------------------------------------------------------------- 1. suspendidos y retirados
def _bajas(estado: str) -> list[dict]:
    est = ("SUSPENDIDO", "RETIRADO") if estado == "ambos" else (estado.upper(),)
    hoy = date.today()
    out = []
    for x in filas(
            "SELECT u.id, u.nombre, u.cedula, u.movil, u.telefono, u.direccion_principal, u.estado, "
            "IF(u.estado='RETIRADO', a.fecha_retirado, DATE(a.fecha_suspendido)) desde, "
            "(SELECT COUNT(*) FROM facturas f WHERE f.idcliente=u.id AND f.estado='No pagado' AND f.total>0) n_deuda, "
            "(SELECT COALESCE(SUM(f.total),0) FROM facturas f WHERE f.idcliente=u.id AND f.estado='No pagado') deuda, "
            "(SELECT MAX(f.pago) FROM facturas f WHERE f.idcliente=u.id AND f.estado='pagado') ult_pago "
            "FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE u.estado IN (" + ",".join(f"'{e}'" for e in est) + ")"):
        x = dict(x)
        if x["desde"] and str(x["desde"]).startswith("0000"):
            x["desde"] = None
        if x["ult_pago"] and str(x["ult_pago"]).startswith("0000"):
            x["ult_pago"] = None
        x["meses"] = _meses(x["desde"], hoy)
        out.append(x)
    return out


def _filtrar(lista, mmin: int, mmax: int, q: str, deuda: str):
    q = q.strip().lower()
    return [x for x in lista if x["meses"] >= mmin and (mmax < 0 or x["meses"] <= mmax)
            and (not q or q in f"{x['nombre']} {x['cedula']} {x['direccion_principal']} {x['id']}".lower())
            and (deuda != "con" or float(x["deuda"] or 0) > 0) and (deuda != "sin" or float(x["deuda"] or 0) <= 0)]


@r.get(BASE)
def inicio(request: Request):
    from fastapi.responses import RedirectResponse
    return RedirectResponse(BASE + "/bajas", status_code=303)


@r.get(BASE + "/bajas")
def bajas(request: Request, estado: str = "SUSPENDIDO", mmin: int = 1, mmax: int = -1, q: str = "", deuda: str = "", orden: str = "meses"):
    if estado not in ("SUSPENDIDO", "RETIRADO", "ambos"):
        estado = "SUSPENDIDO"
    todos = _bajas(estado)
    tramos = []
    for i, (a, b, t) in enumerate([(0, 0, "Menos de 1 mes"), (1, 1, "1 mes"), (2, 2, "2 meses"), (3, 3, "3 meses"), (4, 4, "4 meses"),
                                   (5, 5, "5 meses"), (6, 11, "6 a 11 meses"), (12, -1, "12 meses o más"), (-1, -1, "Sin fecha")]):
        xs = [x for x in todos if (x["meses"] == -1 if a == -1 else x["meses"] >= a and (b < 0 or x["meses"] <= b))]
        tramos.append({"t": t, "a": a, "b": b, "n": len(xs), "deuda": sum(float(x["deuda"] or 0) for x in xs),
                       "con_deuda": sum(1 for x in xs if float(x["deuda"] or 0) > 0)})
    lista = _filtrar(todos, mmin, mmax, q, deuda)
    lista.sort(key=(lambda x: -float(x["deuda"] or 0)) if orden == "deuda" else (lambda x: (-x["meses"], x["nombre"] or "")))
    from . import recojo
    eq = recojo.estado_equipos([int(x["id"]) for x in lista[:1500]])
    vend = recojo.vendedores_de([int(x["id"]) for x in lista[:1500]])
    for x in lista[:1500]:
        x["eq"] = eq.get(int(x["id"]))
        x["vendedor"] = vend.get(int(x["id"]), "")
        # desde este año: retirados, o suspendidos hace 3 meses o más (los más antiguos no se persiguen salvo que tengan orden)
        x["pide_eq"] = bool(x["eq"]) or (bool(x["desde"]) and x["desde"].year == date.today().year and (x["estado"] == "RETIRADO" or x["meses"] >= 3))
    from . import acceso
    op = getattr(request.state, "op", None)
    marca = any(acceso.puede_permiso(op, k) for k in ("crm/campo/ordenes", "crm/campo/admin"))
    return _pagina(request, "rep_bajas.html", marca=marca, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""),
                   volver=str(request.url.path) + ("?" + str(request.url.query) if request.url.query else ""), titulo="Reporte: suspendidos y retirados", tab="bajas", estado=estado, mmin=mmin, mmax=mmax,
                   q=q, deuda=deuda, orden=orden, lista=lista[:1500], total=len(lista), tramos=tramos,
                   suma=sum(float(x["deuda"] or 0) for x in lista), exportar=_puede(request, "exportar"))


@r.get(BASE + "/bajas.csv")
def bajas_csv(request: Request, estado: str = "SUSPENDIDO", mmin: int = 1, mmax: int = -1, q: str = "", deuda: str = ""):
    if estado not in ("SUSPENDIDO", "RETIRADO", "ambos"):
        estado = "SUSPENDIDO"
    lista = sorted(_filtrar(_bajas(estado), mmin, mmax, q, deuda), key=lambda x: (-x["meses"], x["nombre"] or ""))
    b = io.StringIO()
    w = csv.writer(b, delimiter=";")
    w.writerow(["Nº", "Cliente", "DNI/RUC", "Celular", "Teléfono", "Dirección", "Estado", "Desde", "Meses", "Facturas impagas", "Deuda", "Último pago"])
    for x in lista:
        w.writerow([x["id"], x["nombre"], x["cedula"], x["movil"], x["telefono"], x["direccion_principal"], x["estado"],
                    x["desde"].strftime("%d/%m/%Y") if x["desde"] else "", x["meses"] if x["meses"] >= 0 else "", x["n_deuda"],
                    f"{float(x['deuda'] or 0):.2f}", x["ult_pago"].strftime("%d/%m/%Y") if x["ult_pago"] else ""])
    return Response("﻿" + b.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{estado.lower()}_{mmin}m_{date.today():%Y%m%d}.csv"'})


# ---------------------------------------------------------------- 2. cobranza del mes
def _cohorte(anio: int, mes: int) -> list[dict]:
    ini = date(anio, mes, 1)
    fin = date(anio + (mes == 12), mes % 12 + 1, 1)
    out = []
    for x in filas(
            "SELECT f.id, f.idcliente, f.vencimiento, f.pago, f.estado, f.total, u.nombre, u.cedula, u.movil, u.estado est_cli, "
            "COALESCE(a.corteautomatico,0) gracia, a.fecha_suspendido, a.fecha_retirado "
            "FROM facturas f JOIN usuarios u ON u.id=f.idcliente LEFT JOIN tblavisouser a ON a.cliente=u.id "
            "WHERE f.tipo=2 AND f.estado<>'anulado' AND f.total>0 AND f.vencimiento>=:i AND f.vencimiento<:f", i=ini, f=fin):
        x = dict(x)
        x["corte"] = x["vencimiento"] + timedelta(days=int(x["gracia"] or 0))
        pagada = x["estado"] == "pagado" and x["pago"] and not str(x["pago"]).startswith("0000")
        x["pago_ok"] = x["pago"] if pagada else None
        x["al_corte"] = bool(pagada and x["pago"] < x["corte"])  # pagó antes del corte
        out.append(x)
    return out


@r.get(BASE + "/cobranza")
def cobranza(request: Request, mes: str = "", ver: str = ""):
    hoy = date.today()
    try:
        anio, m = (int(p) for p in (mes or f"{hoy:%Y-%m}").split("-")[:2])
        date(anio, m, 1)
    except ValueError:
        anio, m = hoy.year, hoy.month
    xs = _cohorte(anio, m)
    cortes = sorted({x["corte"] for x in xs})
    corte = max(cortes, key=lambda d: sum(1 for x in xs if x["corte"] == d)) if cortes else date(anio, m, 4)
    total = len(xs)
    antes = [x for x in xs if x["al_corte"]]
    no_corte = [x for x in xs if not x["al_corte"]]
    recup = [x for x in no_corte if x["pago_ok"]]
    sin = [x for x in no_corte if not x["pago_ok"]]
    sin_est = {e: [x for x in sin if x["est_cli"] == e] for e in ("ACTIVO", "SUSPENDIDO", "RETIRADO")}
    # curva: por día desde el corte, cuántos de los que no pagaron al corte ya se recuperaron
    curva, ac = [], 0
    if no_corte:
        dmax = max([x["pago_ok"] for x in recup] + [min(hoy, date(anio + (m == 12), m % 12 + 1, 1) + timedelta(days=60)), corte])
        d = corte
        por_dia = {}
        for x in recup:
            por_dia[max(x["pago_ok"], corte)] = por_dia.get(max(x["pago_ok"], corte), 0) + 1
        while d <= min(dmax, hoy) and len(curva) < 120:
            ac += por_dia.get(d, 0)
            curva.append({"d": d, "n": por_dia.get(d, 0), "ac": ac, "pend": len(no_corte) - ac})
            d += timedelta(days=1)
    detalle = {"sin": sin, "recuperados": recup, "sin_activo": sin_est["ACTIVO"], "sin_suspendido": sin_est["SUSPENDIDO"],
               "sin_retirado": sin_est["RETIRADO"], "no_corte": no_corte}.get(ver, [])
    detalle = sorted(detalle, key=lambda x: (x["pago_ok"] or date.max, x["nombre"] or ""))
    if ver in ("sin", "sin_activo"):
        detalle = [dict(x) for x in detalle]
        ids = [int(x["idcliente"]) for x in detalle if x["est_cli"] == "ACTIVO"]
        if ids:
            rs = filas("SELECT l.idcliente, MAX(l.fechalog) f, SUBSTRING_INDEX(GROUP_CONCAT(COALESCE(o.nombre, IF(l.operador=0,'Sistema',l.operador)) ORDER BY l.fechalog DESC), ',', 1) quien "
                       "FROM logsistema l LEFT JOIN login o ON o.id=l.operador WHERE l.idcliente IN (" + ",".join(str(i) for i in ids) + ") "
                       "AND l.fechalog>=:c AND l.log LIKE 'Servicio Activado%' GROUP BY l.idcliente", c=corte)
            rq = {int(x["idcliente"]): f"{x['quien']} · {x['f']:%d/%m %H:%M}" for x in rs}
            for x in detalle:
                x["react"] = rq.get(int(x["idcliente"]), "")
    meses = [f"{hoy.year + (hoy.month - 1 - i) // 12}-{(hoy.month - 1 - i) % 12 + 1:02d}" for i in range(-1, 18)]
    return _pagina(request, "rep_cobranza.html", titulo="Reporte: cobranza del mes", tab="cobranza", mes=f"{anio}-{m:02d}", meses=meses,
                   mes_txt=f"{MESES_TXT[m]} {anio}", total=total, antes=len(antes), no_corte=len(no_corte), recup=len(recup), sin=len(sin),
                   sin_est={k: len(v) for k, v in sin_est.items()}, monto_sin=sum(float(x["total"]) for x in sin),
                   monto_recup=sum(float(x["total"]) for x in recup), corte=corte, curva=curva, ver=ver, detalle=detalle, hoy=hoy,
                   mtxt=MESES_TXT, exportar=_puede(request, "exportar"))


@r.get(BASE + "/cobranza.csv")
def cobranza_csv(request: Request, mes: str = "", ver: str = "no_corte"):
    anio, m = (int(p) for p in mes.split("-")[:2])
    xs = [x for x in _cohorte(anio, m) if not x["al_corte"]]
    sel = {"sin": [x for x in xs if not x["pago_ok"]], "recuperados": [x for x in xs if x["pago_ok"]], "sin_activo": [x for x in xs if not x["pago_ok"] and x["est_cli"] == "ACTIVO"],
           "sin_suspendido": [x for x in xs if not x["pago_ok"] and x["est_cli"] == "SUSPENDIDO"],
           "sin_retirado": [x for x in xs if not x["pago_ok"] and x["est_cli"] == "RETIRADO"]}.get(ver, xs)
    b = io.StringIO()
    w = csv.writer(b, delimiter=";")
    w.writerow(["Nº cliente", "Cliente", "DNI/RUC", "Celular", "Factura", "Vence", "Corte", "Monto", "Pagó el", "Estado del cliente hoy"])
    for x in sel:
        w.writerow([x["idcliente"], x["nombre"], x["cedula"], x["movil"], x["id"], x["vencimiento"].strftime("%d/%m/%Y"), x["corte"].strftime("%d/%m/%Y"),
                    f"{float(x['total']):.2f}", x["pago_ok"].strftime("%d/%m/%Y") if x["pago_ok"] else "", x["est_cli"]])
    return Response("﻿" + b.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="cobranza_{mes}_{ver}.csv"'})


def _activos_deuda(mmin: int = 0, q: str = "") -> list[dict]:
    """Clientes con servicio ACTIVO que tienen facturas vencidas sin pagar (Julio 18/12)."""
    hoy = date.today()
    xs = [dict(x) for x in filas(
        "SELECT u.id idcliente, u.nombre, u.cedula, u.movil, COUNT(*) nf, SUM(f.total) deuda, MIN(f.vencimiento) desde, MAX(f.vencimiento) ultima "
        "FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.tipo=2 AND f.estado='No pagado' AND f.total>0 AND f.vencimiento<CURDATE() "
        "AND u.estado='ACTIVO' GROUP BY u.id ORDER BY deuda DESC")]
    if not xs:
        return []
    ids = ",".join(str(int(x["idcliente"])) for x in xs)
    pagos = {int(p["idcliente"]): p["f"] for p in filas(f"SELECT idcliente, MAX(pago) f FROM facturas WHERE tipo=2 AND estado='pagado' AND idcliente IN ({ids}) GROUP BY idcliente")}
    react = {int(p["idcliente"]): p for p in filas(
        "SELECT l.idcliente, MAX(l.fechalog) f, SUBSTRING_INDEX(GROUP_CONCAT(COALESCE(o.nombre, IF(l.operador=0,'Sistema',l.operador)) ORDER BY l.fechalog DESC), ',', 1) quien "
        f"FROM logsistema l LEFT JOIN login o ON o.id=l.operador WHERE l.idcliente IN ({ids}) AND l.log LIKE 'Servicio Activado%' GROUP BY l.idcliente")}
    prom = {int(p["idcliente"]): p["f"] for p in filas(f"SELECT idcliente, MAX(fechalimite) f FROM iw_promesas WHERE estado='activa' AND idcliente IN ({ids}) GROUP BY idcliente")}
    out = []
    for x in xs:
        d = x["desde"]
        x["meses"] = (hoy.year - d.year) * 12 + hoy.month - d.month + (1 if hoy.day >= d.day else 0)
        x["ult_pago"] = pagos.get(int(x["idcliente"]))
        r_ = react.get(int(x["idcliente"]))
        x["react"] = f"{r_['quien']} · {r_['f']:%d/%m/%Y %H:%M}" if r_ else ""
        x["promesa"] = prom.get(int(x["idcliente"]))
        x["tipo"] = "Deuda antigua (más de 2 meses)" if x["meses"] > 2 else "Reactivado sin pagar este mes" if x["meses"] <= 1 else "Debe 2 meses"
        if x["meses"] < mmin:
            continue
        if q and q.lower() not in f"{x['nombre']} {x['cedula']} {x['idcliente']}".lower():
            continue
        out.append(x)
    return out


@r.get(BASE + "/activos-deuda")
def activos_deuda(request: Request, mmin: int = 0, q: str = ""):
    xs = _activos_deuda(mmin, q)
    grupos = {}
    for x in xs:
        g = grupos.setdefault(x["tipo"], {"n": 0, "t": 0.0})
        g["n"] += 1
        g["t"] += float(x["deuda"])
    return _pagina(request, "rep_activos_deuda.html", titulo="Reporte: activos con deuda", tab="activos", xs=xs, mmin=mmin, q=q, grupos=grupos,
                   total=sum(float(x["deuda"]) for x in xs), exportar=_puede(request, "exportar"))


@r.get(BASE + "/activos-deuda.csv")
def activos_deuda_csv(request: Request, mmin: int = 0, q: str = ""):
    b = io.StringIO()
    w = csv.writer(b, delimiter=";")
    w.writerow(["Nº cliente", "Cliente", "DNI/RUC", "Celular", "Facturas vencidas", "Deuda", "Debe desde", "Meses", "Último pago", "Última reactivación", "Promesa activa", "Tipo"])
    for x in _activos_deuda(mmin, q):
        w.writerow([x["idcliente"], x["nombre"], x["cedula"], x["movil"], x["nf"], f"{float(x['deuda']):.2f}", x["desde"].strftime("%d/%m/%Y"), x["meses"],
                    x["ult_pago"].strftime("%d/%m/%Y") if x["ult_pago"] else "", x["react"], x["promesa"].strftime("%d/%m/%Y") if x["promesa"] else "", x["tipo"]])
    return Response("﻿" + b.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="activos_con_deuda_{date.today():%Y%m%d}.csv"'})


# ---------------------------------------------------------------- clientes nuevos (instalados en los últimos 3 meses) que no pagan (Julio 18/12)
def ventana_nuevos(hoy: date | None = None) -> tuple[date, date]:
    """Los 3 meses completos anteriores al mes dado (por defecto el actual): en diciembre, del 1 de septiembre al 30 de noviembre."""
    hoy = hoy or date.today()
    m = hoy.month - 3
    ini = date(hoy.year + (m - 1) // 12, (m - 1) % 12 + 1, 1)
    return ini, date(hoy.year, hoy.month, 1)


def alcance_ventas(op) -> list[int] | None:
    """None = todos; si no, los vendedores (ids de ficha) que ve: él mismo y su equipo."""
    from . import acceso
    from . import ventas_campo as vc
    if not op or acceso.es_libre(op) or acceso.puede_permiso(op, "crm/campo/admin") or acceso.puede_permiso(op, "crm/rrhh/menu"):
        return None  # admin: todos (Julio 18/12: jefes, supervisores y coordinación solo su equipo; vendedor lo suyo)
    me = valor("SELECT id FROM iw_crm_personal WHERE operador_id=:o AND interno=0 AND activo=1", o=int(op["id"]))
    if not me:
        return []
    return list({int(me), *[int(i) for i in vc.equipo_de(int(me))]})


def nuevos_sin_pagar(alc: list[int] | None = None, solo_problema: bool = False, ref: date | None = None,
                     desde: date | None = None, hasta: date | None = None) -> list[dict]:
    ini, fin = (desde, hasta) if desde and hasta else ventana_nuevos(ref)
    if alc is not None and not alc:
        return []
    filtro = "" if alc is None else f" AND v.vendedor_id IN ({','.join(str(int(i)) for i in alc)})"
    xs = [dict(x) for x in filas(
        "SELECT v.cliente_id idcliente, MIN(v.instalado) instalado, MAX(v.vendedor_id) vendedor_id, u.nombre, u.movil, u.cedula, u.estado est_cli, "
        "p.nombre vendedor FROM iw_erp_ventas v JOIN usuarios u ON u.id=v.cliente_id LEFT JOIN iw_crm_personal p ON p.id=v.vendedor_id "
        f"WHERE v.estado='instalada' AND v.instalado>=:i AND v.instalado<:f AND v.cliente_id>0{filtro} GROUP BY v.cliente_id", i=ini, f=fin)]
    if not xs:
        return []
    ids = ",".join(str(int(x["idcliente"])) for x in xs)
    fac = {int(x["idcliente"]): x for x in filas(
        "SELECT idcliente, SUM(estado='pagado') pagadas, SUM(estado='No pagado' AND total>0 AND vencimiento<CURDATE()) vencidas, "
        "SUM(IF(estado='No pagado' AND total>0 AND vencimiento<CURDATE(), total, 0)) deuda, MAX(IF(estado='pagado', pago, NULL)) ult_pago, "
        "MIN(IF(estado='No pagado' AND total>0 AND vencimiento<CURDATE(), vencimiento, NULL)) debe_desde, COUNT(*) emitidas, "
        "SUM(vencimiento<:i) previas, SUM(IF(estado='pagado', total, 0)) cobrado, "
        "SUBSTRING_INDEX(GROUP_CONCAT(estado ORDER BY vencimiento), ',', 1) primera "
        f"FROM facturas WHERE tipo=2 AND estado<>'anulado' AND idcliente IN ({ids}) GROUP BY idcliente", i=ini - timedelta(days=31))}
    # cobrado en sus primeros 3 meses (facturas que vencieron dentro de los 92 días desde la instalación): comparable entre trimestres
    p90: dict[int, float] = {}
    inst = {int(x["idcliente"]): x["instalado"] for x in xs}
    for f_ in filas(f"SELECT idcliente, vencimiento, total FROM facturas WHERE tipo=2 AND estado='pagado' AND idcliente IN ({ids})"):
        d0 = inst.get(int(f_["idcliente"]))
        if d0 and f_["vencimiento"] and f_["vencimiento"] <= (d0.date() if hasattr(d0, "date") else d0) + timedelta(days=92):
            p90[int(f_["idcliente"])] = p90.get(int(f_["idcliente"]), 0.0) + float(f_["total"] or 0)
    out = []
    for x in xs:
        f = fac.get(int(x["idcliente"])) or {}
        x["cobrado90"] = p90.get(int(x["idcliente"]), 0.0)
        if int(f.get("previas") or 0):
            continue  # ya era cliente antes (migración o servicio adicional): no es un cliente nuevo
        x.update({k: f.get(k) for k in ("pagadas", "vencidas", "deuda", "ult_pago", "debe_desde", "emitidas", "cobrado", "primera")})
        pag, ven = int(x["pagadas"] or 0), int(x["vencidas"] or 0)
        x["situacion"] = "Nunca pagó" if ven and not pag else "Dejó de pagar" if ven else "Al día"
        if solo_problema and x["situacion"] == "Al día":
            continue
        out.append(x)
    orden = {"Nunca pagó": 0, "Dejó de pagar": 1, "Al día": 2}
    return sorted(out, key=lambda x: (orden[x["situacion"]], -(float(x["deuda"] or 0)), x["nombre"] or ""))


def _mes_ref(mes: str) -> date:
    hoy = date.today()
    try:
        a, m = (int(p) for p in mes.split("-")[:2])
        return date(a, m, 1)
    except (ValueError, AttributeError):
        return date(hoy.year, hoy.month, 1)


def _mas_meses(d: date, n: int) -> date:
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def kpi_trimestre(xs: list[dict], ini: date, fin: date) -> dict:
    """Indicadores de un grupo de clientes nuevos (Julio 18/12)."""
    n = len(xs)
    c = lambda f: sum(1 for x in xs if f(x))  # noqa: E731
    pct = lambda a: round(a * 100 / n, 1) if n else 0.0  # noqa: E731
    k = {"ini": ini, "fin": fin - timedelta(days=1), "n": n,
         "al_dia": c(lambda x: x["situacion"] == "Al día"), "nunca": c(lambda x: x["situacion"] == "Nunca pagó"),
         "dejo": c(lambda x: x["situacion"] == "Dejó de pagar"), "primera": c(lambda x: x.get("primera") == "pagado"),
         "activos": c(lambda x: x["est_cli"] == "ACTIVO"), "suspendidos": c(lambda x: x["est_cli"] == "SUSPENDIDO"),
         "retirados": c(lambda x: x["est_cli"] == "RETIRADO"),
         "cobrado": sum(float(x.get("cobrado") or 0) for x in xs), "cobrado90": sum(float(x.get("cobrado90") or 0) for x in xs), "deuda": sum(float(x.get("deuda") or 0) for x in xs)}
    k.update({"p_al_dia": pct(k["al_dia"]), "p_nunca": pct(k["nunca"]), "p_dejo": pct(k["dejo"]), "p_primera": pct(k["primera"]),
              "p_activos": pct(k["activos"]), "p_perdida": pct(k["suspendidos"] + k["retirados"]), "p_moroso": pct(k["nunca"] + k["dejo"]),
              "ticket": round(k["cobrado"] / n, 2) if n else 0, "ticket90": round(k["cobrado90"] / n, 2) if n else 0})
    meses = {}
    for x in xs:
        meses.setdefault(f"{x['instalado']:%Y-%m}", []).append(x)
    k["por_mes"] = [{"mes": f"{MESES_TXT[int(m[5:])].capitalize()} {m[:4]}", "n": len(v), "al_dia": sum(1 for x in v if x["situacion"] == "Al día"),
                     "nunca": sum(1 for x in v if x["situacion"] == "Nunca pagó"), "dejo": sum(1 for x in v if x["situacion"] == "Dejó de pagar"),
                     "activos": sum(1 for x in v if x["est_cli"] == "ACTIVO")} for m, v in sorted(meses.items())]
    vend = {}
    for x in xs:
        vend.setdefault((x["vendedor"] or "Sin vendedor").title(), []).append(x)
    k["por_vendedor"] = sorted(({"nombre": nm, "n": len(v), "al_dia": sum(1 for x in v if x["situacion"] == "Al día"),
                                 "moroso": sum(1 for x in v if x["situacion"] != "Al día"), "perdidos": sum(1 for x in v if x["est_cli"] != "ACTIVO"),
                                 "deuda": sum(float(x.get("deuda") or 0) for x in v)} for nm, v in vend.items()), key=lambda v: -v["n"])
    for v in k["por_vendedor"]:
        v["p_moroso"] = round(v["moroso"] * 100 / v["n"], 1) if v["n"] else 0
    return k


@r.get("/erp/seguimiento")
def nuevos(request: Request, ver: str = "problema", vendedor: int = 0, mes: str = "", tab: str = "clientes", a: str = "", b: str = ""):
    alc = alcance_ventas(getattr(request.state, "op", None))
    hoy = date.today()
    ref = _mes_ref(mes)
    ini, fin = ventana_nuevos(ref)
    meses = [_mas_meses(date(hoy.year, hoy.month, 1), -i) for i in range(0, 25)]
    ctx = {"tab": tab, "mes": f"{ref:%Y-%m}", "meses": meses, "ini": ini, "fin": fin - timedelta(days=1), "mtxt": MESES_TXT,
           "titulo": "Seguimiento últimos 3 meses", "alcance": "todos" if alc is None else ("tuyos" if len(alc or []) == 1 else "de tu equipo")}
    if tab == "kpi":
        xs = nuevos_sin_pagar(alc, ref=ref)
        pini, pfin = ventana_nuevos(_mas_meses(ref, -3))
        ctx.update(k=kpi_trimestre(xs, ini, fin), p=kpi_trimestre(nuevos_sin_pagar(alc, ref=_mas_meses(ref, -3)), pini, pfin))
        return _pagina(request, "rep_seg_kpi.html", **ctx)
    if tab == "comparar":
        ra, rb = _mes_ref(a) if a else _mas_meses(ref, -3), _mes_ref(b) if b else ref
        serie = []
        for i in range(5, -1, -1):  # últimos 6 trimestres sin solaparse, terminando en el mes elegido
            r_ = _mas_meses(ref, -3 * i)
            ii, ff = ventana_nuevos(r_)
            serie.append(dict(kpi_trimestre(nuevos_sin_pagar(alc, ref=r_), ii, ff), ref=f"{r_:%Y-%m}"))
        ka = kpi_trimestre(nuevos_sin_pagar(alc, ref=ra), *ventana_nuevos(ra))
        kb = kpi_trimestre(nuevos_sin_pagar(alc, ref=rb), *ventana_nuevos(rb))
        ctx.update(serie=serie, ka=ka, kb=kb, a=f"{ra:%Y-%m}", b=f"{rb:%Y-%m}")
        return _pagina(request, "rep_seg_comp.html", **ctx)
    xs = nuevos_sin_pagar(alc, ref=ref)
    vendedores = sorted({(int(x["vendedor_id"] or -1), (x["vendedor"] or "Sin vendedor").title()) for x in xs}, key=lambda v: v[1])
    tot = {s_: [x for x in xs if x["situacion"] == s_] for s_ in ("Nunca pagó", "Dejó de pagar", "Al día")}
    sel = [x for x in xs if (ver == "todos" or (ver == "problema" and x["situacion"] != "Al día") or x["situacion"] == ver) and (not vendedor or int(x["vendedor_id"] or -1) == vendedor)]
    ctx.update(xs=sel, tot=tot, total=len(xs), ver=ver, vendedor=vendedor, vendedores=vendedores, exportar=_puede(request, "exportar") or alc is not None)
    return _pagina(request, "rep_nuevos.html", **ctx)


@r.get("/erp/seguimiento.csv")
def nuevos_csv(request: Request, mes: str = ""):
    xs = nuevos_sin_pagar(alcance_ventas(getattr(request.state, "op", None)), ref=_mes_ref(mes))
    b = io.StringIO()
    w = csv.writer(b, delimiter=";")
    w.writerow(["Nº cliente", "Cliente", "DNI/RUC", "Celular", "Vendedor", "Instalado", "Estado hoy", "Situación", "Facturas pagadas", "Vencidas sin pagar", "Deuda", "Debe desde", "Último pago"])
    for x in xs:
        w.writerow([x["idcliente"], x["nombre"], x["cedula"], x["movil"], x["vendedor"] or "", x["instalado"].strftime("%d/%m/%Y"), x["est_cli"], x["situacion"],
                    int(x["pagadas"] or 0), int(x["vencidas"] or 0), f"{float(x['deuda'] or 0):.2f}", x["debe_desde"].strftime("%d/%m/%Y") if x["debe_desde"] else "",
                    x["ult_pago"].strftime("%d/%m/%Y") if x["ult_pago"] else ""])
    return Response("﻿" + b.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="clientes_nuevos_sin_pagar_{date.today():%Y%m%d}.csv"'})
