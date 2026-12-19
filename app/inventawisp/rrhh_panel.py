"""Panel de Recursos Humanos (rol «RRHH ERP») — Julio 18/12.

RRHH ve a todo el personal (no solo a «su gente»), registra y edita fichas, marca asistencia y registra
vacaciones, permisos, descansos médicos y licencias por rango de fechas. El panel resume:
- dotación activa, ingresos y salidas del mes, rotación y personas en periodo de prueba (< 3 meses);
- asistencia del mes (asistencia, faltas, tardanzas) y ranking de faltas/tardanzas;
- quién está ausente hoy y las ausencias próximas;
- fichas incompletas (qué le falta a cada una), cumpleaños del mes y licencias de conducir por vencer.
Permisos: ERP › Recursos humanos (crm/rrhh/menu, crm/rrhh/ausencias).
"""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import text

from .db import engine, fila, filas

r = APIRouter()
BASE = "/erp/rrhh"
TIPOS_AUS = {"V": "Vacaciones", "P": "Permiso", "DM": "Descanso médico", "L": "Licencia", "D": "Descanso"}
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
# qué revisa «ficha completa»: (columna o regla, texto)
_FICHA = [("fecha_nacimiento", "Nacimiento"), ("celular", "Celular"), ("direccion", "Dirección"), ("fecha_ingreso", "Fecha de ingreso"),
          ("modalidad", "Modalidad"), ("cuenta", "Cuenta de pago"), ("talla_polo", "Tallas"), ("jefe_id", "Jefe a cargo")]
_LISTO = False


def tablas():
    global _LISTO
    if _LISTO:
        return
    from . import crm, rrhh
    crm.tablas()
    rrhh.tablas()
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_ausencias (id INT AUTO_INCREMENT PRIMARY KEY, personal_id INT NOT NULL, tipo VARCHAR(2) NOT NULL, "
                       "desde DATE NOT NULL, hasta DATE NOT NULL, nota VARCHAR(200) NOT NULL DEFAULT '', anulada TINYINT NOT NULL DEFAULT 0, "
                       "creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY p (personal_id), KEY d (desde, hasta))"))
    _LISTO = True


def _op(request) -> int:
    return int((request.state.op or {}).get("id") or 0)


def _puede(request, p: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, p)


def _ir(url, ok="", error=""):
    from . import ventas_campo as vc
    return vc._ir(url, ok=ok, error=error)


def _faltantes(p: dict) -> list[str]:
    out = []
    for k, t in _FICHA:
        if k == "cuenta":
            if not ((p.get("cuenta_numero") or "").strip() or (p.get("cci") or "").strip()):
                out.append(t)
        elif k == "jefe_id":
            if not p.get("jefe_id") and p.get("rol") not in ("admin_erp", "jefe_ventas", "jefe_planta", "rrhh", ""):
                out.append(t)
        elif not p.get(k) or str(p.get(k)).strip() in ("", "0000-00-00"):
            out.append(t)
    return out


def _antig(d) -> str:
    if not d or str(d).startswith("0000"):
        return "—"
    hoy = date.today()
    m = (hoy.year - d.year) * 12 + hoy.month - d.month - (hoy.day < d.day)
    if m < 1:
        return f"{(hoy - d).days} días"
    return f"{m // 12} a {m % 12} m" if m >= 12 else f"{m} meses"


def _marcar_rango(c, pid: int, tipo: str, desde: date, hasta: date, op: int, nota: str) -> int:
    """Pone la marca en la asistencia de cada día del rango (domingos y feriados quedan como no laborables)."""
    from . import rrhh
    libres = rrhh.feriados_rango(desde, hasta)
    n, d = 0, desde
    while d <= hasta:
        if d.weekday() != 6 and d not in libres:
            c.execute(text("INSERT INTO iw_rrhh_asistencia (personal_id, fecha, marca, nota, marcado, marcado_por) VALUES (:p, :f, :m, :n, NOW(), :o) "
                           "ON DUPLICATE KEY UPDATE marca=VALUES(marca), nota=VALUES(nota), marcado=NOW(), marcado_por=VALUES(marcado_por)"),
                      {"p": pid, "f": d, "m": tipo, "n": nota[:160], "o": op})
            n += 1
        d += timedelta(days=1)
    return n


@r.get(BASE, response_class=HTMLResponse)
def panel(request: Request, anio: int = 0, mes: int = 0):
    from .main import pagina
    from . import rrhh
    tablas()
    hoy = date.today()
    anio, mes = anio or hoy.year, mes or hoy.month
    ini = date(anio, mes, 1)
    fin = date(anio + (mes == 12), mes % 12 + 1, 1) - timedelta(days=1)
    gente = [dict(x) for x in filas(
        "SELECT p.*, t.nombre tipo, j.nombre jefe FROM iw_crm_personal p LEFT JOIN iw_crm_personal_tipos t ON t.id=p.tipo_id "
        "LEFT JOIN iw_crm_personal j ON j.id=p.jefe_id WHERE p.interno=0 ORDER BY p.nombre")]
    act = [p for p in gente if p["activo"]]
    ingresos = [p for p in gente if p["fecha_ingreso"] and ini <= p["fecha_ingreso"] <= fin]
    salidas = [p for p in gente if p["fecha_salida"] and ini <= p["fecha_salida"] <= fin]
    prueba = [p for p in act if p["fecha_ingreso"] and (hoy - p["fecha_ingreso"]).days < 90]
    por_tipo: dict[str, int] = {}
    ext_tipo: dict[str, int] = {}  # Julio 18/12: los externos se desglosan dentro de cada tipo
    for p in act:
        por_tipo[p["tipo"] or "Sin tipo"] = por_tipo.get(p["tipo"] or "Sin tipo", 0) + 1
        if (p.get("modalidad") or "") == "Externo":
            ext_tipo[p["tipo"] or "Sin tipo"] = ext_tipo.get(p["tipo"] or "Sin tipo", 0) + 1
    # asistencia del mes
    cnt = {k: 0 for k in rrhh.MARCAS}
    per: dict[int, dict] = {}
    for x in filas("SELECT personal_id, marca, COUNT(*) n FROM iw_rrhh_asistencia WHERE fecha BETWEEN :d AND :h GROUP BY personal_id, marca", d=ini, h=fin):
        cnt[x["marca"]] = cnt.get(x["marca"], 0) + int(x["n"])
        per.setdefault(int(x["personal_id"]), {})[x["marca"]] = int(x["n"])
    base_as = cnt.get("A", 0) + cnt.get("T", 0) + cnt.get("F", 0)
    pct_as = round(100 * (cnt.get("A", 0) + cnt.get("T", 0)) / base_as) if base_as else None
    nombres = {int(p["id"]): p for p in gente}
    ranking = sorted(({"p": nombres[i], "F": m.get("F", 0), "T": m.get("T", 0)} for i, m in per.items()
                      if i in nombres and (m.get("F") or m.get("T"))), key=lambda x: (-x["F"], -x["T"]))[:10]
    # ausencias
    aus = [dict(x) for x in filas(
        "SELECT a.*, p.nombre, l.nombre quien FROM iw_rrhh_ausencias a JOIN iw_crm_personal p ON p.id=a.personal_id LEFT JOIN login l ON l.id=a.creado_por "
        "WHERE a.anulada=0 AND a.hasta>=:h ORDER BY a.desde LIMIT 60", h=hoy - timedelta(days=30))]
    for a in aus:
        a["tipo_txt"] = TIPOS_AUS.get(a["tipo"], a["tipo"])
        a["dias"] = (a["hasta"] - a["desde"]).days + 1
        a["estado"] = "hoy" if a["desde"] <= hoy <= a["hasta"] else ("prox" if a["desde"] > hoy else "pasada")
    hoy_aus = [a for a in aus if a["estado"] == "hoy"]
    # fichas
    incompletas = []
    for p in act:
        f = _faltantes(p)
        if f:
            incompletas.append({"p": p, "falta": f})
    incompletas.sort(key=lambda x: -len(x["falta"]))
    cumple = sorted((p for p in act if p["fecha_nacimiento"] and p["fecha_nacimiento"].month == mes), key=lambda p: p["fecha_nacimiento"].day)
    for p in cumple:
        p["edad"] = anio - p["fecha_nacimiento"].year
    lic = sorted((p for p in act if p.get("es_chofer") and p.get("brevete_vence") and p["brevete_vence"] <= hoy + timedelta(days=45)),
                 key=lambda p: p["brevete_vence"])
    rot = round(100 * len(salidas) / max(len(act) + len(salidas), 1), 1)
    for p in gente:
        p["antig"] = _antig(p["fecha_ingreso"])
    return pagina(request, "rrhh_panel.html", titulo="Recursos humanos", anio=anio, mes=mes, meses=MESES, hoy=hoy,
                  act=act, ingresos=ingresos, salidas=salidas, prueba=prueba, por_tipo=sorted(((t, n, ext_tipo.get(t, 0)) for t, n in por_tipo.items()), key=lambda x: -x[1]),
                  n_ext=sum(ext_tipo.values()),
                  cnt=cnt, pct_as=pct_as, ranking=ranking, aus=aus, hoy_aus=hoy_aus, incompletas=incompletas, cumple=cumple, lic=lic,
                  rot=rot, tipos_aus=TIPOS_AUS, marcas=rrhh.MARCAS, campos_ficha=[t for _, t in _FICHA],
                  aus_edit=_puede(request, "crm/rrhh/ausencias"), editar=_puede(request, "crm/personal/editar"),
                  nuevo=_puede(request, "crm/personal/nuevo"), anios=range(hoy.year - 2, hoy.year + 2),
                  gente_sel=[p for p in act])


@r.post(BASE + "/ausencias")
async def ausencia_nueva(request: Request):
    tablas()
    f = await request.form()
    try:
        pid = int(f.get("personal_id") or 0)
        tipo = str(f.get("tipo") or "")
        desde = date.fromisoformat(str(f.get("desde") or "")[:10])
        hasta = date.fromisoformat(str(f.get("hasta") or "")[:10])
    except ValueError:
        return _ir(BASE, error="Revisa la persona y las fechas")
    nota = " ".join(str(f.get("nota") or "").split())[:200]
    if tipo not in TIPOS_AUS:
        return _ir(BASE, error="Elige el tipo de ausencia")
    if hasta < desde:
        return _ir(BASE, error="La fecha «hasta» es anterior a «desde»")
    if (hasta - desde).days > 120:
        return _ir(BASE, error="El rango no puede pasar de 120 días")
    p = fila("SELECT id, nombre FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
    if not p:
        return _ir(BASE, error="Elige a la persona")
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_rrhh_ausencias (personal_id, tipo, desde, hasta, nota, creado_por) VALUES (:p, :t, :d, :h, :n, :o)"),
                  {"p": pid, "t": tipo, "d": desde, "h": hasta, "n": nota, "o": _op(request)})
        n = _marcar_rango(c, pid, tipo, desde, hasta, _op(request), nota or TIPOS_AUS[tipo])
    return _ir(BASE, ok=f"{TIPOS_AUS[tipo]} de {p['nombre']} registrada del {desde:%d/%m} al {hasta:%d/%m} ({n} días marcados en Asistencia)")


@r.post(BASE + "/ausencias/{aid:int}/anular")
def ausencia_anular(request: Request, aid: int):
    tablas()
    a = fila("SELECT * FROM iw_rrhh_ausencias WHERE id=:i AND anulada=0", i=aid)
    if not a:
        return _ir(BASE, error="Esa ausencia ya no existe")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_rrhh_ausencias SET anulada=1 WHERE id=:i"), {"i": aid})
        # quita de Asistencia solo los días que siguen con esa misma marca
        c.execute(text("DELETE FROM iw_rrhh_asistencia WHERE personal_id=:p AND fecha BETWEEN :d AND :h AND marca=:m"),
                  {"p": a["personal_id"], "d": a["desde"], "h": a["hasta"], "m": a["tipo"]})
    return _ir(BASE, ok="Ausencia anulada y quitada de Asistencia")
