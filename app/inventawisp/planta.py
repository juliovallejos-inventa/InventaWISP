"""ERP › Jefatura de planta: el jefe de planta, sus técnicos, sus funciones y sus metas por actividad.

- Escala: Administrador ERP → Jefes de planta → Técnicos (el mismo «Jefe a cargo» de Personal).
- Funciones del técnico (puede tener varias): Técnico instalador (instalaciones domésticas), Técnico de planta externa,
  Técnico de planta interna.
- Metas del mes por actividad: instalaciones, migraciones, averías y otras. El administrador pone la meta del jefe de
  planta (total de su equipo) y el jefe la reparte entre sus técnicos.
- Lo hecho: instalaciones y migraciones se cuentan solas (ventas que el técnico confirmó instaladas en ERP › Técnico).
  Averías y otras actividades se contarán cuando se registren (pendiente de definir de dónde salen).
Permisos: crm/campo/admin = nivel Administrador; crm/campo/planta = jefe de planta.
"""
from datetime import date, datetime

from fastapi import APIRouter, Request
from sqlalchemy import text

from . import rrhh
from . import ventas_campo as vc
from .db import engine, filas, una_vez
from .metas import MESES, _avance, _mes

r = APIRouter()
BASE = "/erp/planta"
RAIZ = 0
FUNCIONES = {"instalador": "Técnico instalador", "planta_externa": "Técnico de planta externa", "planta_interna": "Técnico de planta interna"}
ACTIVIDADES = {"instalaciones": "Instalaciones", "migraciones": "Migraciones", "averias": "Averías", "otras": "Otras actividades"}
CUENTA_SOLA = tuple(ACTIVIDADES)  # todo se cuenta solo: ventas instaladas + órdenes de trabajo cerradas
TECNICOS = ("tecnico", "lider_cuadrilla")


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_erp_tecnico_funciones (personal_id INT NOT NULL, funcion VARCHAR(20) NOT NULL, "
                       "PRIMARY KEY (personal_id, funcion)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_erp_metas_tec (mes CHAR(7) NOT NULL, personal_id INT NOT NULL, actividad VARCHAR(20) NOT NULL, "
                       "meta INT NOT NULL DEFAULT 0, asignado_por INT NOT NULL DEFAULT 0, actualizado DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "PRIMARY KEY (mes, personal_id, actividad)) DEFAULT CHARSET=utf8mb4"))


def funciones_de(pid: int) -> list[str]:
    tablas()
    return [x["funcion"] for x in filas("SELECT funcion FROM iw_erp_tecnico_funciones WHERE personal_id=:p", p=pid)]


def _gente() -> dict[int, dict]:
    return {int(x["id"]): dict(x) for x in filas(
        "SELECT p.id, p.nombre, p.rol, p.jefe_id, p.grupo_id, p.operador_id, g.nombre nequipo FROM iw_crm_personal p "
        "LEFT JOIN iw_rrhh_grupos g ON g.id=p.grupo_id WHERE p.interno=0 AND p.activo=1")}


def _hijos(gente, pid) -> list[int]:
    """Administración → jefes de planta y técnicos sin jefe de planta; jefe de planta → sus técnicos."""
    if pid == RAIZ:
        jefes = [i for i, x in gente.items() if x["rol"] == "jefe_planta"]
        sueltos = [i for i, x in gente.items() if x["rol"] in TECNICOS
                   and not (x["jefe_id"] and gente.get(int(x["jefe_id"]), {}).get("rol") == "jefe_planta")]
        return sorted(jefes, key=lambda i: gente[i]["nombre"] or "") + sorted(sueltos, key=lambda i: gente[i]["nombre"] or "")
    from . import rrhh
    ja = rrhh.jefes_apoyo()
    return sorted((i for i, x in gente.items() if x["rol"] in TECNICOS and (int(x["jefe_id"] or 0) == pid or pid in ja.get(i, ()))),
                  key=lambda i: gente[i]["nombre"] or "")


def _mi_nodo(request):
    me = vc.yo(request)
    from . import acceso
    if acceso.es_libre(request.state.op) or vc._puede(request, "admin"):
        return RAIZ, me
    if me and me["rol"] == "jefe_planta":
        return int(me["id"]), me
    return None, me


def _hecho(desde, hasta) -> dict[int, dict]:
    """Por técnico (login): instalaciones y migraciones de ventas confirmadas en el mes."""
    out = {}
    for x in filas("SELECT tecnico_id l, SUM(tipo<>'migracion') i, SUM(tipo='migracion') m FROM iw_erp_ventas "
                   "WHERE estado='instalada' AND tecnico_id>0 AND instalado>=:d AND instalado<:h GROUP BY tecnico_id", d=desde, h=hasta):
        out[int(x["l"])] = {"instalaciones": int(x["i"] or 0), "migraciones": int(x["m"] or 0)}
    return out


def _fila(gente, i, hecho, metas, funcs, ords):
    x = gente[i]
    equipo = [i] + (_hijos(gente, i) if x["rol"] == "jefe_planta" else [])
    logro = {a: sum((hecho.get(int(gente[j]["operador_id"] or 0)) or {}).get(a, 0) + (ords.get(j) or {}).get(a, 0) for j in equipo)
             for a in CUENTA_SOLA}
    acts = []
    for a, n in ACTIVIDADES.items():
        meta = metas.get((i, a), 0)
        lg = logro.get(a)
        acts.append({"k": a, "n": n, "meta": meta, "logro": lg, "avance": _avance(lg, meta) if lg is not None else None})
    medibles = [a["avance"] for a in acts if a["avance"] is not None]
    hijos = _hijos(gente, i) if x["rol"] == "jefe_planta" else []
    return {**x, "rol_txt": rrhh.ROLES.get(x["rol"] or "", ""), "acts": acts, "funciones": funcs.get(i, []),
            "rendimiento": round(sum(min(a, 150) for a in medibles) / len(medibles)) if medibles else None,
            "es_jefe": x["rol"] == "jefe_planta", "nhijos": len(hijos), "sin_usuario": not x["operador_id"],
            "repartido": {a: sum(metas.get((h, a), 0) for h in hijos) for a in ACTIVIDADES}}


@r.get(BASE)
def ver(request: Request):
    vc.tablas()
    tablas()
    clave, desde, hasta = _mes(request.query_params.get("mes"))
    gente = _gente()
    propio, me = _mi_nodo(request)
    if propio is None:
        return vc._ir("/erp/tecnico", error="Jefatura de planta es para el Administrador ERP y los jefes de planta")
    q = request.query_params.get("de", "")
    de = int(q) if q.isdigit() and int(q) in gente and gente[int(q)]["rol"] == "jefe_planta" and (propio == RAIZ or int(q) == propio) else propio
    hecho = _hecho(desde, hasta)
    from . import ordenes
    ords = ordenes.hechas_por_tecnico(desde, hasta)
    metas = {(int(x["personal_id"]), x["actividad"]): int(x["meta"] or 0) for x in filas("SELECT * FROM iw_erp_metas_tec WHERE mes=:m", m=clave)}
    funcs = {}
    for x in filas("SELECT personal_id, funcion FROM iw_erp_tecnico_funciones"):
        funcs.setdefault(int(x["personal_id"]), []).append(x["funcion"])
    filas_h = []
    for h in _hijos(gente, de):
        f = _fila(gente, h, hecho, metas, funcs, ords)
        f["sub"] = [_fila(gente, t, hecho, metas, funcs, ords) for t in _hijos(gente, h)] if f["es_jefe"] else []
        filas_h.append(f)
    cab = _fila(gente, de, hecho, metas, funcs, ords) if de in gente else None
    hoy = date.today()
    opciones, d = [], hoy.replace(day=1)
    d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    for _ in range(14):
        opciones.append((f"{d:%Y-%m}", f"{MESES[d.month]} {d.year}"))
        d = date(d.year - (d.month == 1), (d.month - 2) % 12 + 1, 1)
    return vc._pagina(request, "erp_planta.html", titulo="Jefatura de planta", mes=clave, mes_txt=f"{MESES[desde.month]} {desde.year}",
                      opciones=opciones, filas=filas_h, cab=cab, edita=de == propio, de=de, es_raiz=de == RAIZ,
                      funciones=FUNCIONES, actividades=ACTIVIDADES, cuenta_sola=CUENTA_SOLA)


@r.post(BASE + "/guardar")
async def guardar(request: Request):
    tablas()
    form = await request.form()
    clave, _, _ = _mes(form.get("mes"))
    gente = _gente()
    propio, _me = _mi_nodo(request)
    permitidos = set(_hijos(gente, propio)) if propio is not None else set()
    # funciones: los técnicos que el que mira tiene a cargo (el admin, todos)
    from . import rrhh
    ja = rrhh.jefes_apoyo()
    tecnicos = {i for i, x in gente.items() if x["rol"] in TECNICOS and (propio == RAIZ or int(x["jefe_id"] or 0) == propio or propio in ja.get(i, ()))}
    cambios = 0
    try:
        with engine.begin() as c:
            for key, val in form.items():
                p = key.split("_", 2)  # meta_<pid>_<actividad>
                if len(p) == 3 and p[0] == "meta" and p[1].isdigit() and p[2] in ACTIVIDADES:
                    pid = int(p[1])
                    if pid not in permitidos:
                        raise ValueError(f"{gente.get(pid, {}).get('nombre', 'Esa persona')} no está directamente a tu cargo")
                    v = str(val or "").strip()
                    if v and (not v.isdigit() or int(v) > 9999):
                        raise ValueError(f"Meta no válida para {gente[pid]['nombre']}: escribe solo números")
                    n = int(v or 0)
                    previo = c.execute(text("SELECT meta FROM iw_erp_metas_tec WHERE mes=:m AND personal_id=:p AND actividad=:a"),
                                       {"m": clave, "p": pid, "a": p[2]}).scalar()
                    if (previo is None and not n) or (previo is not None and int(previo) == n):
                        continue
                    c.execute(text("INSERT INTO iw_erp_metas_tec (mes, personal_id, actividad, meta, asignado_por, actualizado) VALUES (:m, :p, :a, :v, :o, :t) "
                                   "ON DUPLICATE KEY UPDATE meta=:v, asignado_por=:o, actualizado=:t"),
                              {"m": clave, "p": pid, "a": p[2], "v": n, "o": vc._op(request), "t": datetime.now()})
                    cambios += 1
            for pid in tecnicos:
                if f"fx_{pid}" not in form:  # el técnico no estaba en la pantalla
                    continue
                nuevas = {f for f in FUNCIONES if form.get(f"fn_{pid}_{f}")}
                viejas = {x[0] for x in c.execute(text("SELECT funcion FROM iw_erp_tecnico_funciones WHERE personal_id=:p"), {"p": pid})}
                if nuevas != viejas:
                    c.execute(text("DELETE FROM iw_erp_tecnico_funciones WHERE personal_id=:p"), {"p": pid})
                    for f in nuevas:
                        c.execute(text("INSERT INTO iw_erp_tecnico_funciones (personal_id, funcion) VALUES (:p, :f)"), {"p": pid, "f": f})
                    cambios += 1
    except ValueError as e:
        return vc._ir(f"{BASE}?mes={clave}", error=str(e))
    if cambios:
        from . import crud
        crud.log(0, vc._op(request), f"Jefatura de planta {clave}: {cambios} cambio{'s' if cambios != 1 else ''} en metas o funciones de técnicos")
    return vc._ir(f"{BASE}?mes={clave}", ok=f"Guardado ({cambios} cambio{'s' if cambios != 1 else ''})" if cambios else "Sin cambios")


def mi_meta_tecnico(pid: int, lid: int) -> dict | None:
    """Metas del mes del técnico (ficha pid, usuario lid) y cómo va (para su pantalla ERP › Técnico)."""
    if not pid:
        return None
    tablas()
    clave, desde, hasta = _mes(None)
    metas = {x["actividad"]: int(x["meta"] or 0) for x in filas("SELECT actividad, meta FROM iw_erp_metas_tec WHERE mes=:m AND personal_id=:p",
                                                                     m=clave, p=int(pid))}
    if not any(metas.values()):
        return None
    from . import ordenes
    h = dict(_hecho(desde, hasta).get(int(lid or 0), {}))
    for a, n in ordenes.hechas_por_tecnico(desde, hasta).get(int(pid), {}).items():
        h[a] = h.get(a, 0) + n
    acts = [{"n": n, "meta": metas.get(a, 0), "logro": h.get(a, 0) if a in CUENTA_SOLA else None,
             "avance": _avance(h.get(a, 0), metas.get(a, 0)) if a in CUENTA_SOLA else None} for a, n in ACTIVIDADES.items() if metas.get(a)]
    return {"mes": MESES[desde.month], "acts": acts}
