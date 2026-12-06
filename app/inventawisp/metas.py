"""ERP › Metas y resultados: la escala de metas de ventas Jefe de ventas → Supervisores → Vendedores.

- La jefatura (o el Administrador ERP) ve a cada supervisor con lo que logró su equipo en el mes, abre el detalle de sus
  vendedores y le asigna la meta del mes al supervisor.
- El supervisor ve su meta (la que le puso la jefatura) y la reparte entre sus vendedores.
- La meta es de ventas INSTALADAS en el mes (solo cuenta lo que el técnico confirmó).
Permisos: crm/campo/jefatura (metas de supervisores) y crm/campo/supervisor (metas de sus vendedores).
"""
from datetime import date, datetime

from fastapi import APIRouter, Request
from sqlalchemy import text

from . import ventas_campo as vc
from .db import engine, filas

r = APIRouter()
BASE = "/erp/metas"
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]


def tablas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_erp_metas (mes CHAR(7) NOT NULL, personal_id INT NOT NULL, meta INT NOT NULL DEFAULT 0, "
                       "asignado_por INT NOT NULL DEFAULT 0, actualizado DATETIME DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (mes, personal_id)) "
                       "DEFAULT CHARSET=utf8mb4"))


def _mes(s: str | None) -> tuple[str, date, date]:
    hoy = date.today()
    try:
        a, m = (int(x) for x in (s or "").split("-")[:2])
        d = date(a, m, 1)
    except (ValueError, TypeError):
        d = hoy.replace(day=1)
    h = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return f"{d:%Y-%m}", d, h


def _gente() -> dict[int, dict]:
    return {int(x["id"]): dict(x) for x in filas(
        "SELECT p.id, p.nombre, p.rol, p.jefe_id, p.grupo_id, p.operador_id, g.nombre nequipo FROM iw_crm_personal p "
        "LEFT JOIN iw_rrhh_grupos g ON g.id=p.grupo_id WHERE p.interno=0 AND p.activo=1")}


def _cifras(desde: date, hasta: date) -> dict[int, dict]:
    """Por vendedor: instaladas del mes (y por tipo), registradas, en agenda, en bandeja y anuladas."""
    out = {}
    for x in filas("SELECT v.vendedor_id id, "
                   "SUM(v.estado='instalada' AND v.instalado>=:d AND v.instalado<:h) inst, "
                   "SUM(v.estado='instalada' AND v.instalado>=:d AND v.instalado<:h AND v.tipo='internet') t_internet, "
                   "SUM(v.estado='instalada' AND v.instalado>=:d AND v.instalado<:h AND v.tipo='duo') t_duo, "
                   "SUM(v.estado='instalada' AND v.instalado>=:d AND v.instalado<:h AND v.tipo='migracion') t_migracion, "
                   "SUM(v.estado='instalada' AND v.instalado>=:d AND v.instalado<:h AND v.tipo='adicional') t_adicional, "
                   "SUM(v.creado>=:d AND v.creado<:h) reg, "
                   "SUM(v.estado IN ('asignada','en_curso','reprogramada')) agenda, SUM(v.estado IN ('prospecto','preventa')) bandeja, "
                   "SUM(v.estado='anulada' AND v.anulado>=:d AND v.anulado<:h) anul "
                   "FROM iw_erp_ventas v WHERE v.vendedor_id IS NOT NULL GROUP BY v.vendedor_id", d=desde, h=hasta):
        out[int(x["id"])] = {k: int(x[k] or 0) for k in x.keys() if k != "id"}
    return out


CAMPOS = ("inst", "t_internet", "t_duo", "t_migracion", "t_adicional", "reg", "agenda", "bandeja", "anul")


def _suma(ids, cif) -> dict:
    t = {k: 0 for k in CAMPOS}
    for i in ids:
        for k in CAMPOS:
            t[k] += (cif.get(i) or {}).get(k, 0)
    return t


def _avance(logro: int, meta: int) -> int | None:
    return round(100 * logro / meta) if meta else None


def _alcance(request):
    """(supervisores visibles, edita metas de supervisores, ficha propia)."""
    gente = _gente()
    me = vc.yo(request)
    sups = [p for p in gente.values() if p["rol"] == "supervisor"]
    jefatura = vc._puede(request, "jefatura") or vc._puede(request, "admin")
    if jefatura and vc.ve_todo(request, me):
        return gente, sups, True, me
    if jefatura and me and me["rol"] in ("jefe_ventas", "admin_erp"):
        rama = set(vc.equipo_de(int(me["id"])))
        return gente, [s for s in sups if s["id"] in rama], True, me
    if me and me["rol"] == "supervisor":
        return gente, [gente[int(me["id"])]] if int(me["id"]) in gente else [], False, me
    return gente, [], False, me


@r.get(BASE)
def ver(request: Request):
    vc.tablas()
    tablas()
    vc.sincronizar()
    clave, desde, hasta = _mes(request.query_params.get("mes"))
    gente, sups, edita_sup, me = _alcance(request)
    cif = _cifras(desde, hasta)
    metas = {int(x["personal_id"]): int(x["meta"]) for x in filas("SELECT personal_id, meta FROM iw_erp_metas WHERE mes=:m", m=clave)}
    filas_sup = []
    for s in sorted(sups, key=lambda x: x["nombre"] or ""):
        equipo = [i for i in vc.equipo_de(int(s["id"])) if i in gente]
        vends = []
        for i in equipo:
            if i == s["id"] and not cif.get(i):
                continue
            p = gente[i]
            c = {**{k: 0 for k in CAMPOS}, **(cif.get(i) or {})}
            vends.append({**p, **c, "meta": metas.get(i, 0), "avance": _avance(c["inst"], metas.get(i, 0)), "es_sup": i == s["id"]})
        vends.sort(key=lambda x: (x["es_sup"], -x["inst"], x["nombre"] or ""))
        tot = _suma(equipo, cif)
        meta = metas.get(int(s["id"]), 0)
        repartido = sum(v["meta"] for v in vends if not v["es_sup"])
        jefe = gente.get(int(s["jefe_id"] or 0))
        filas_sup.append({**s, **tot, "meta": meta, "avance": _avance(tot["inst"], meta), "repartido": repartido, "vendedores": vends,
                          "nvend": sum(1 for v in vends if not v["es_sup"]), "jefe": jefe["nombre"] if jefe else "",
                          "edita_vend": edita_sup or (me and int(me["id"]) == int(s["id"]))})
    tot = {k: sum(x[k] for x in filas_sup) for k in CAMPOS}
    meta_tot = sum(x["meta"] for x in filas_sup)
    hoy = date.today()
    dias_mes = (hasta - desde).days
    transcurrido = min(max((hoy - desde).days + 1, 0), dias_mes) if desde <= hoy else 0
    opciones = []
    d = hoy.replace(day=1)
    for _ in range(12):
        opciones.append((f"{d:%Y-%m}", f"{MESES[d.month]} {d.year}"))
        d = date(d.year - (d.month == 1), (d.month - 2) % 12 + 1, 1)
    return vc._pagina(request, "erp_metas.html", titulo="Metas y resultados", mes=clave, mes_txt=f"{MESES[desde.month]} {desde.year}",
                      opciones=opciones, sups=filas_sup, tot=tot, meta_tot=meta_tot, avance_tot=_avance(tot["inst"], meta_tot),
                      edita_sup=edita_sup, ritmo=round(100 * transcurrido / dias_mes) if dias_mes else 0,
                      es_supervisor=bool(me and me["rol"] == "supervisor" and not edita_sup))


@r.post(BASE + "/guardar")
async def guardar(request: Request):
    tablas()
    form = await request.form()
    clave, _, _ = _mes(form.get("mes"))
    gente, sups, edita_sup, me = _alcance(request)
    ids_sup = {int(s["id"]) for s in sups}
    cambios = 0
    try:
        for k, val in form.items():
            if not k.startswith("meta_"):
                continue
            pid = int(k[5:]) if k[5:].isdigit() else 0
            v = str(val or "").strip()
            if pid not in gente or v == "":
                continue
            if not v.isdigit() or int(v) > 9999:
                raise ValueError(f"Meta no válida para {gente[pid]['nombre']}: usa un número de ventas instaladas")
            if pid in ids_sup:
                if not edita_sup:
                    raise ValueError("Solo la jefatura asigna la meta del supervisor")
            elif not any(pid in vc.equipo_de(int(s)) and (edita_sup or (me and int(me["id"]) == s)) for s in ids_sup):
                raise ValueError(f"{gente[pid]['nombre']} no está en tu equipo")
            with engine.begin() as c:
                previo = c.execute(text("SELECT meta FROM iw_erp_metas WHERE mes=:m AND personal_id=:p"), {"m": clave, "p": pid}).scalar()
                if previo is not None and int(previo) == int(v):
                    continue
                c.execute(text("INSERT INTO iw_erp_metas (mes, personal_id, meta, asignado_por, actualizado) VALUES (:m, :p, :v, :o, :t) "
                               "ON DUPLICATE KEY UPDATE meta=:v, asignado_por=:o, actualizado=:t"),
                          {"m": clave, "p": pid, "v": int(v), "o": vc._op(request), "t": datetime.now()})
            cambios += 1
    except ValueError as e:
        return vc._ir(f"{BASE}?mes={clave}", error=str(e))
    if cambios:
        from . import crud
        crud.log(0, vc._op(request), f"Metas de ventas {clave}: {cambios} cambio{'s' if cambios != 1 else ''} (ERP › Metas y resultados)")
    return vc._ir(f"{BASE}?mes={clave}", ok=f"Metas guardadas ({cambios} cambio{'s' if cambios != 1 else ''})" if cambios else "Sin cambios")


# ---------------------------------------------------------------- vista anual (administración de metas por año)
@r.get(BASE + "/anual")
def anual(request: Request):
    vc.tablas()
    tablas()
    hoy = date.today()
    q = request.query_params.get("anio", "")
    anio = int(q) if q.isdigit() and 2000 < int(q) < 2100 else hoy.year
    gente, sups, edita_sup, me = _alcance(request)
    metas = {(int(x["personal_id"]), x["mes"]): int(x["meta"]) for x in filas(
        "SELECT personal_id, mes, meta FROM iw_erp_metas WHERE mes LIKE :a", a=f"{anio}-%")}
    # instaladas por vendedor y mes del año
    inst = {}
    for x in filas("SELECT vendedor_id id, MONTH(instalado) m, COUNT(*) n FROM iw_erp_ventas WHERE estado='instalada' AND vendedor_id IS NOT NULL "
                   "AND instalado>=:d AND instalado<:h GROUP BY vendedor_id, MONTH(instalado)", d=date(anio, 1, 1), h=date(anio + 1, 1, 1)):
        inst[(int(x["id"]), int(x["m"]))] = int(x["n"])
    filas_sup = []
    for s in sorted(sups, key=lambda x: x["nombre"] or ""):
        equipo = [i for i in vc.equipo_de(int(s["id"])) if i in gente]
        meses = []
        for m in range(1, 13):
            clave = f"{anio}-{m:02d}"
            meta = metas.get((int(s["id"]), clave), 0)
            logro = sum(inst.get((i, m), 0) for i in equipo)
            futuro = date(anio, m, 1) > hoy
            meses.append({"mes": clave, "meta": meta, "logro": logro, "avance": _avance(logro, meta), "futuro": futuro,
                          "actual": anio == hoy.year and m == hoy.month})
        tm, tl = sum(x["meta"] for x in meses), sum(x["logro"] for x in meses)
        jefe = gente.get(int(s["jefe_id"] or 0))
        filas_sup.append({**s, "meses": meses, "meta": tm, "logro": tl, "avance": _avance(tl, tm), "jefe": jefe["nombre"] if jefe else ""})
    tot_mes = [{"meta": sum(s["meses"][m]["meta"] for s in filas_sup), "logro": sum(s["meses"][m]["logro"] for s in filas_sup)} for m in range(12)]
    for t in tot_mes:
        t["avance"] = _avance(t["logro"], t["meta"])
    tm, tl = sum(t["meta"] for t in tot_mes), sum(t["logro"] for t in tot_mes)
    anios = sorted({hoy.year + 1, hoy.year, anio} | {int(x["a"]) for x in filas("SELECT DISTINCT LEFT(mes, 4) a FROM iw_erp_metas")}
                   | {int(x["a"]) for x in filas("SELECT DISTINCT YEAR(instalado) a FROM iw_erp_ventas WHERE instalado IS NOT NULL")}, reverse=True)
    return vc._pagina(request, "erp_metas_anual.html", titulo="Metas por año", anio=anio, anios=anios, sups=filas_sup, tot_mes=tot_mes,
                      tot={"meta": tm, "logro": tl, "avance": _avance(tl, tm)}, edita_sup=edita_sup, meses_txt=[m[:3] for m in MESES[1:]])


@r.post(BASE + "/anual")
async def anual_guardar(request: Request):
    tablas()
    form = await request.form()
    q = str(form.get("anio") or "")
    anio = int(q) if q.isdigit() and 2000 < int(q) < 2100 else date.today().year
    gente, sups, edita_sup, me = _alcance(request)
    if not edita_sup:
        return vc._ir(f"{BASE}/anual?anio={anio}", error="Solo la jefatura asigna las metas de los supervisores")
    ids_sup = {int(s["id"]) for s in sups}
    cambios = 0
    with engine.begin() as c:
        for k, val in form.items():
            partes = k.split("_")  # meta_<pid>_<mm>
            if len(partes) != 3 or partes[0] != "meta" or not partes[1].isdigit() or not partes[2].isdigit():
                continue
            pid, m, v = int(partes[1]), int(partes[2]), str(val or "").strip()
            if pid not in ids_sup or not 1 <= m <= 12:
                continue
            clave = f"{anio}-{m:02d}"
            previo = c.execute(text("SELECT meta FROM iw_erp_metas WHERE mes=:m AND personal_id=:p"), {"m": clave, "p": pid}).scalar()
            if v == "" and previo is None:
                continue
            if v and (not v.isdigit() or int(v) > 9999):
                return vc._ir(f"{BASE}/anual?anio={anio}", error=f"Meta no válida para {gente[pid]['nombre']} en {MESES[m]}")
            nuevo = int(v or 0)
            if previo is not None and int(previo) == nuevo:
                continue
            c.execute(text("INSERT INTO iw_erp_metas (mes, personal_id, meta, asignado_por, actualizado) VALUES (:m, :p, :v, :o, :t) "
                           "ON DUPLICATE KEY UPDATE meta=:v, asignado_por=:o, actualizado=:t"),
                      {"m": clave, "p": pid, "v": nuevo, "o": vc._op(request), "t": datetime.now()})
            cambios += 1
    if cambios:
        from . import crud
        crud.log(0, vc._op(request), f"Metas de supervisores {anio}: {cambios} cambio{'s' if cambios != 1 else ''} (ERP › Metas por año)")
    return vc._ir(f"{BASE}/anual?anio={anio}", ok=f"Metas del {anio} guardadas ({cambios} cambio{'s' if cambios != 1 else ''})" if cambios else "Sin cambios")
