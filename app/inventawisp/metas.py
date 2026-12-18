"""ERP › Metas y resultados: metas en cascada Administrador ERP → Jefes de ventas → Supervisores → Vendedores.

- El Administrador ERP le pone la meta del mes a cada jefe de ventas.
- Cada jefe la reparte entre sus supervisores (y vendedores directos) como quiera; lo que importa es cumplir el total.
- Cada supervisor la reparte entre sus vendedores.
- La meta puede ser en CANTIDAD de ventas instaladas, en MONTO (S/, suma de lo que paga al mes el cliente: costo de su servicio; si aún no tiene, el precio del plan) o ambas.
  Con la cantidad se muestra el monto estimado según el precio promedio de las ventas instaladas.
- Solo cuenta lo INSTALADO (confirmado por el técnico). Cada uno edita solo las metas de quienes tiene directamente a cargo;
  más abajo puede mirar.
Permisos: crm/campo/admin o jefatura sin ficha = nivel Administrador; crm/campo/jefatura = jefe; crm/campo/supervisor = supervisor.
"""
from datetime import date, datetime

from fastapi import APIRouter, Request
from sqlalchemy import text

from . import rrhh
from . import ventas_campo as vc
from .db import engine, filas, valor, una_vez

r = APIRouter()
BASE = "/erp/metas"
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
CAMPOS = ("inst", "monto", "t_internet", "t_duo", "t_migracion", "t_adicional", "t_portabilidad", "reg", "agenda", "bandeja", "anul")
RAIZ = 0  # nodo virtual: el Administrador ERP


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_erp_metas (mes CHAR(7) NOT NULL, personal_id INT NOT NULL, meta INT NOT NULL DEFAULT 0, "
                       "asignado_por INT NOT NULL DEFAULT 0, actualizado DATETIME DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (mes, personal_id)) "
                       "DEFAULT CHARSET=utf8mb4"))
        cols = {x[0] for x in c.execute(text("SHOW COLUMNS FROM iw_erp_metas"))}
        if "monto" not in cols:
            c.execute(text("ALTER TABLE iw_erp_metas ADD COLUMN monto DECIMAL(12,2) NOT NULL DEFAULT 0 AFTER meta"))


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


def _hijos(gente: dict, pid: int) -> list[int]:
    """A cargo directo: Administración → jefes de ventas; persona → quienes la tienen de jefe y los de los equipos que lidera sin jefe."""
    if pid == RAIZ:
        return sorted((i for i, x in gente.items() if x["rol"] == "jefe_ventas"), key=lambda i: gente[i]["nombre"] or "")
    lidera = {int(g["id"]) for g in filas("SELECT id FROM iw_rrhh_grupos WHERE lider_id=:p", p=pid)}
    out = [i for i, x in gente.items() if i != pid and (int(x["jefe_id"] or 0) == pid
                                                         or (not x["jefe_id"] and x["grupo_id"] and int(x["grupo_id"]) in lidera))]
    orden = {"jefe_ventas": 0, "supervisor": 1, "vendedor": 2}
    return sorted(out, key=lambda i: (orden.get(gente[i]["rol"], 3), gente[i]["nombre"] or ""))


def _rama(gente, pid: int) -> list[int]:
    if pid == RAIZ:
        return list(gente)
    return [i for i in vc.equipo_de(pid) if i in gente]


def _cifras(desde: date, hasta: date) -> dict[int, dict]:
    """Por vendedor: instaladas del mes, su monto (lo que paga el cliente), por tipo, registradas, en agenda, en bandeja y anuladas."""
    out = {}
    en = "v.estado='instalada' AND v.instalado>=:d AND v.instalado<:h"
    for x in filas(f"SELECT v.vendedor_id id, SUM({en}) inst, SUM(IF({en}, COALESCE(NULLIF(v.precio, 0), pf.costo, 0), 0)) monto, "
                   f"SUM({en} AND v.tipo='internet') t_internet, SUM({en} AND v.tipo='duo') t_duo, "
                   f"SUM({en} AND v.tipo='migracion') t_migracion, SUM({en} AND v.tipo='adicional') t_adicional, SUM({en} AND v.tipo='portabilidad') t_portabilidad, "
                   "SUM(v.creado>=:d AND v.creado<:h) reg, SUM(v.estado IN ('asignada','en_curso','reprogramada')) agenda, "
                   "SUM(v.estado IN ('prospecto','preventa')) bandeja, SUM(v.estado='anulada' AND v.anulado>=:d AND v.anulado<:h) anul "
                   "FROM iw_erp_ventas v LEFT JOIN perfiles pf ON pf.id=v.perfil_id WHERE v.vendedor_id IS NOT NULL GROUP BY v.vendedor_id",
                   d=desde, h=hasta):
        out[int(x["id"])] = {k: (float(x[k] or 0) if k == "monto" else int(x[k] or 0)) for k in CAMPOS}
    return out


def _promedio() -> float:
    """Precio promedio de una venta instalada (últimos 6 meses; si no hay, el de los planes activos)."""
    p = valor("SELECT AVG(COALESCE(NULLIF(v.precio, 0), pf.costo)) FROM iw_erp_ventas v LEFT JOIN perfiles pf ON pf.id=v.perfil_id "
              "WHERE v.estado='instalada' AND v.instalado >= DATE_SUB(CURDATE(), INTERVAL 6 MONTH) AND COALESCE(NULLIF(v.precio, 0), pf.costo)>0")
    if not p:
        p = valor("SELECT AVG(costo) FROM perfiles WHERE is_disabled=0 AND costo>0")
    return round(float(p or 0), 2)


def _suma(ids, cif) -> dict:
    t = {k: 0 for k in CAMPOS}
    for i in ids:
        for k in CAMPOS:
            t[k] += (cif.get(i) or {}).get(k, 0)
    t["monto"] = round(t["monto"], 2)
    return t


def _avance(logro, meta) -> int | None:
    return round(100 * float(logro) / float(meta)) if meta else None


def cumplimiento(av_cant, av_monto) -> str:
    """Regla para todos los niveles: la meta se cumple si alcanza CUALQUIERA de las dos (instalaciones o ventas en S/)."""
    ok = [a is not None and a >= 100 for a in (av_cant, av_monto)]
    puestas = sum(a is not None for a in (av_cant, av_monto))
    if not puestas:
        return ""
    if all(ok) or (puestas == 1 and any(ok)):
        return "ambas" if puestas == 2 else "cumplida"
    return "cumplida" if any(ok) else "pendiente"


def _mi_nodo(request):
    """(nodo propio, ficha): RAIZ para el Administrador ERP; la ficha del jefe o supervisor; None si no le toca."""
    me = vc.yo(request)
    if vc._puede(request, "admin") or (vc._puede(request, "jefatura") and vc.ve_todo(request, me)):
        return RAIZ, me
    if me and me["rol"] in ("jefe_ventas", "supervisor", "admin_erp"):
        return int(me["id"]), me
    return None, me


def _metas(clave: str) -> dict[int, dict]:
    return {int(x["personal_id"]): {"meta": int(x["meta"] or 0), "monto": float(x["monto"] or 0)}
            for x in filas("SELECT personal_id, meta, monto FROM iw_erp_metas WHERE mes=:m", m=clave)}


def _nodo(gente, de, propio):
    """`de` si está en la rama del que mira; si no, su propio nodo."""
    if de == propio or (propio == RAIZ and de in gente):
        return de
    if de in gente and de in _rama(gente, propio):
        return de
    return propio


def _miga(gente, de, propio) -> list[tuple[int, str]]:
    out, x = [], de
    while x != propio and x in gente and len(out) < 10:
        out.append((x, gente[x]["nombre"]))
        x = int(gente[x]["jefe_id"]) if gente[x]["jefe_id"] and int(gente[x]["jefe_id"]) in gente else propio
    out.append((propio, "Administración" if propio == RAIZ else gente[propio]["nombre"] if propio in gente else ""))
    return list(reversed(out))


def _fila(gente, i, cif, metas, prom):
    tot = _suma(_rama(gente, i), cif)
    m = metas.get(i, {"meta": 0, "monto": 0})
    hijos = _hijos(gente, i)
    return {**gente[i], **tot, "rol_txt": rrhh.ROLES.get(gente[i]["rol"] or "", ""), "meta": m["meta"], "meta_monto": m["monto"],
            "av_cant": _avance(tot["inst"], m["meta"]), "av_monto": _avance(tot["monto"], m["monto"]),
            "cumple": cumplimiento(_avance(tot["inst"], m["meta"]), _avance(tot["monto"], m["monto"])),
            "estimado": round(m["meta"] * prom, 2) if m["meta"] else 0, "nhijos": len(hijos), "hijos": hijos,
            "repartido": sum(metas.get(h, {}).get("meta", 0) for h in hijos),
            "repartido_monto": round(sum(metas.get(h, {}).get("monto", 0) for h in hijos), 2)}


@r.get(BASE)
def ver(request: Request):
    vc.tablas()
    tablas()
    vc.sincronizar()
    clave, desde, hasta = _mes(request.query_params.get("mes"))
    gente = _gente()
    propio, _me = _mi_nodo(request)
    if propio is None:
        return vc._ir("/erp/vendedor", error="Metas y resultados es para el Administrador ERP, jefes de ventas y supervisores")
    q = request.query_params.get("de", "")
    de = _nodo(gente, int(q) if q.isdigit() else propio, propio)
    cif, metas, prom = _cifras(desde, hasta), _metas(clave), _promedio()
    filas_h = []
    for h in _hijos(gente, de):
        f = _fila(gente, h, cif, metas, prom)
        f["sub"] = [_fila(gente, n, cif, metas, prom) for n in f["hijos"]]
        filas_h.append(f)
    cab = _fila(gente, de, cif, metas, prom) if de in gente else None
    tot = cab if cab else _suma([i for h in filas_h for i in _rama(gente, h["id"])], cif)
    meta_tot = cab["meta"] if cab else sum(f["meta"] for f in filas_h)
    monto_tot = cab["meta_monto"] if cab else round(sum(f["meta_monto"] for f in filas_h), 2)
    hoy = date.today()
    dias = (hasta - desde).days
    transcurrido = min(max((hoy - desde).days + 1, 0), dias) if desde <= hoy else 0
    opciones, d = [], hoy.replace(day=1)
    d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)  # se puede adelantar la meta del mes siguiente
    for _ in range(14):
        opciones.append((f"{d:%Y-%m}", f"{MESES[d.month]} {d.year}"))
        d = date(d.year - (d.month == 1), (d.month - 2) % 12 + 1, 1)
    nivel = "jefes de ventas" if de == RAIZ else ("supervisores" if gente.get(de, {}).get("rol") == "jefe_ventas" else "vendedores")
    return vc._pagina(request, "erp_metas.html", titulo="Metas y resultados", mes=clave, mes_txt=f"{MESES[desde.month]} {desde.year}",
                      opciones=opciones, filas=filas_h, cab=cab, tot=tot, meta_tot=meta_tot, monto_tot=monto_tot,
                      av_cant=_avance(tot["inst"], meta_tot), av_monto=_avance(tot["monto"], monto_tot), prom=prom,
                      edita=de == propio, de=de, propio=propio, miga=_miga(gente, de, propio), nivel=nivel,
                      ritmo=round(100 * transcurrido / dias) if dias else 0, es_raiz=de == RAIZ)


def _guardar_meta(c, clave, pid, cant, monto, op) -> bool:
    previo = c.execute(text("SELECT meta, monto FROM iw_erp_metas WHERE mes=:m AND personal_id=:p"), {"m": clave, "p": pid}).mappings().first()
    cant = (int(previo["meta"]) if previo else 0) if cant is None else cant
    monto = (float(previo["monto"]) if previo else 0) if monto is None else monto
    if previo and int(previo["meta"]) == int(cant) and float(previo["monto"]) == float(monto):
        return False
    if not previo and not cant and not monto:
        return False
    c.execute(text("INSERT INTO iw_erp_metas (mes, personal_id, meta, monto, asignado_por, actualizado) VALUES (:m, :p, :v, :mo, :o, :t) "
                   "ON DUPLICATE KEY UPDATE meta=:v, monto=:mo, asignado_por=:o, actualizado=:t"),
              {"m": clave, "p": pid, "v": int(cant), "mo": monto, "o": op, "t": datetime.now()})
    return True


def _num(v, nombre, entero=True):
    v = str(v or "").strip().replace(",", "")
    if v == "":
        return 0
    try:
        n = int(v) if entero else round(float(v), 2)
    except ValueError:
        raise ValueError(f"Meta no válida para {nombre}: escribe solo números") from None
    if n < 0 or n > (9999 if entero else 9_999_999):
        raise ValueError(f"Meta fuera de rango para {nombre}")
    return n


@r.post(BASE + "/guardar")
async def guardar(request: Request):
    tablas()
    form = await request.form()
    clave, _, _ = _mes(form.get("mes"))
    gente = _gente()
    propio, _me = _mi_nodo(request)
    permitidos = set(_hijos(gente, propio)) if propio is not None else set()
    cambios = 0
    try:
        ids = {int(k.split("_")[1]) for k in form.keys() if k.startswith(("cant_", "monto_")) and k.split("_")[1].isdigit()}
        with engine.begin() as c:
            for pid in ids:
                if pid not in permitidos:
                    raise ValueError(f"{gente.get(pid, {}).get('nombre', 'Esa persona')} no está directamente a tu cargo: su meta la pone su jefe")
                n = gente[pid]["nombre"]
                cant = _num(form.get(f"cant_{pid}"), n) if f"cant_{pid}" in form else None
                monto = _num(form.get(f"monto_{pid}"), n, False) if f"monto_{pid}" in form else None
                cambios += _guardar_meta(c, clave, pid, cant, monto, vc._op(request))
    except ValueError as e:
        return vc._ir(f"{BASE}?mes={clave}", error=str(e))
    if cambios:
        from . import crud
        crud.log(0, vc._op(request), f"Metas de ventas {clave}: {cambios} cambio{'s' if cambios != 1 else ''} (ERP › Metas y resultados)")
    return vc._ir(f"{BASE}?mes={clave}", ok=f"Metas guardadas ({cambios} cambio{'s' if cambios != 1 else ''})" if cambios else "Sin cambios")


# ---------------------------------------------------------------- vista anual
@r.get(BASE + "/anual")
def anual(request: Request):
    vc.tablas()
    tablas()
    hoy = date.today()
    q = request.query_params.get("anio", "")
    anio = int(q) if q.isdigit() and 2000 < int(q) < 2100 else hoy.year
    tipo = "monto" if request.query_params.get("tipo") == "monto" else "cant"
    gente = _gente()
    propio, _me = _mi_nodo(request)
    if propio is None:
        return vc._ir("/erp/vendedor", error="Las metas por año son para el Administrador ERP, jefes de ventas y supervisores")
    metas = {(int(x["personal_id"]), x["mes"]): (int(x["meta"] or 0), float(x["monto"] or 0)) for x in filas(
        "SELECT personal_id, mes, meta, monto FROM iw_erp_metas WHERE mes LIKE :a", a=f"{anio}-%")}
    logro = {}
    for x in filas("SELECT v.vendedor_id id, MONTH(v.instalado) m, COUNT(*) n, SUM(COALESCE(NULLIF(v.precio, 0), pf.costo, 0)) s FROM iw_erp_ventas v "
                   "LEFT JOIN perfiles pf ON pf.id=v.perfil_id WHERE v.estado='instalada' AND v.vendedor_id IS NOT NULL "
                   "AND v.instalado>=:d AND v.instalado<:h GROUP BY v.vendedor_id, MONTH(v.instalado)", d=date(anio, 1, 1), h=date(anio + 1, 1, 1)):
        logro[(int(x["id"]), int(x["m"]))] = (int(x["n"]), float(x["s"] or 0))
    k = 0 if tipo == "cant" else 1
    filas_a = []
    for h in _hijos(gente, propio):
        rama = _rama(gente, h)
        meses = []
        for m in range(1, 13):
            clave = f"{anio}-{m:02d}"
            meta = metas.get((h, clave), (0, 0))[k]
            lg = sum(logro.get((i, m), (0, 0))[k] for i in rama)
            meses.append({"mes": clave, "meta": meta, "logro": round(lg, 2), "avance": _avance(lg, meta), "futuro": date(anio, m, 1) > hoy,
                          "actual": anio == hoy.year and m == hoy.month})
        tm, tl = sum(x["meta"] for x in meses), sum(x["logro"] for x in meses)
        filas_a.append({**gente[h], "rol_txt": rrhh.ROLES.get(gente[h]["rol"] or "", ""), "meses": meses, "meta": round(tm, 2),
                        "logro": round(tl, 2), "avance": _avance(tl, tm)})
    tot_mes = []
    for m in range(12):
        tm, tl = sum(f["meses"][m]["meta"] for f in filas_a), sum(f["meses"][m]["logro"] for f in filas_a)
        tot_mes.append({"meta": round(tm, 2), "logro": round(tl, 2), "avance": _avance(tl, tm)})
    tm, tl = sum(t["meta"] for t in tot_mes), sum(t["logro"] for t in tot_mes)
    anios = sorted({hoy.year + 1, hoy.year, anio} | {int(x["a"]) for x in filas("SELECT DISTINCT LEFT(mes, 4) a FROM iw_erp_metas")}
                   | {int(x["a"]) for x in filas("SELECT DISTINCT YEAR(instalado) a FROM iw_erp_ventas WHERE instalado IS NOT NULL")}, reverse=True)
    quien = "jefe de ventas" if propio == RAIZ else "persona a tu cargo"
    return vc._pagina(request, "erp_metas_anual.html", titulo="Metas por año", anio=anio, anios=anios, filas=filas_a, tot_mes=tot_mes,
                      tot={"meta": round(tm, 2), "logro": round(tl, 2), "avance": _avance(tl, tm)}, tipo=tipo, quien=quien,
                      meses_txt=[m[:3] for m in MESES[1:]], prom=_promedio(), es_raiz=propio == RAIZ)


@r.post(BASE + "/anual")
async def anual_guardar(request: Request):
    tablas()
    form = await request.form()
    q = str(form.get("anio") or "")
    anio = int(q) if q.isdigit() and 2000 < int(q) < 2100 else date.today().year
    tipo = "monto" if form.get("tipo") == "monto" else "cant"
    volver = f"{BASE}/anual?anio={anio}&tipo={tipo}"
    gente = _gente()
    propio, _me = _mi_nodo(request)
    permitidos = set(_hijos(gente, propio)) if propio is not None else set()
    cambios = 0
    try:
        with engine.begin() as c:
            for key, val in form.items():
                partes = key.split("_")  # meta_<pid>_<mm>
                if len(partes) != 3 or partes[0] != "meta" or not partes[1].isdigit() or not partes[2].isdigit():
                    continue
                pid, m = int(partes[1]), int(partes[2])
                if pid not in permitidos or not 1 <= m <= 12:
                    continue
                n = _num(val, f"{gente[pid]['nombre']} en {MESES[m]}", tipo == "cant")
                cambios += _guardar_meta(c, f"{anio}-{m:02d}", pid, n if tipo == "cant" else None, n if tipo == "monto" else None,
                                         vc._op(request))
    except ValueError as e:
        return vc._ir(volver, error=str(e))
    if cambios:
        from . import crud
        crud.log(0, vc._op(request), f"Metas {anio} ({'monto' if tipo == 'monto' else 'cantidad'}): {cambios} cambio{'s' if cambios != 1 else ''}")
    return vc._ir(volver, ok=f"Metas del {anio} guardadas ({cambios} cambio{'s' if cambios != 1 else ''})" if cambios else "Sin cambios")


def mi_meta(me) -> dict | None:
    """Meta del mes de la persona y cómo va (para su pantalla de Vendedor / Supervisor / Jefatura)."""
    if not me:
        return None
    tablas()
    clave, desde, hasta = _mes(None)
    m = _metas(clave).get(int(me["id"]))
    if not m or not (m["meta"] or m["monto"]):
        return None
    gente = _gente()
    t = _suma(_rama(gente, int(me["id"])) or [int(me["id"])], _cifras(desde, hasta))
    hoy = date.today()
    dias = (hasta - desde).days
    return {"mes": f"{MESES[desde.month]}", "meta": m["meta"], "monto": m["monto"], "inst": t["inst"], "vendido": t["monto"],
            "av_cant": _avance(t["inst"], m["meta"]), "av_monto": _avance(t["monto"], m["monto"]),
            "cumple": cumplimiento(_avance(t["inst"], m["meta"]), _avance(t["monto"], m["monto"])),
            "ritmo": round(100 * ((hoy - desde).days + 1) / dias) if dias else 0, "faltan": max(m["meta"] - t["inst"], 0),
            "faltan_monto": round(max(m["monto"] - t["monto"], 0), 2)}
