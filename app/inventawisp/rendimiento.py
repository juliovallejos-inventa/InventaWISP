"""Rendimiento de vendedores (KPI de ventas) — Julio 18/12.

Lista de todas las personas que registran ventas con sus cifras del año, y un «Analizar» por persona:
ventas mes a mes, clientes que nunca pagaron o dejaron de pagar, comparación con el promedio y un veredicto.
Cada jefe ve a las personas que tiene a cargo; el vendedor ve solo lo suyo (Mi rendimiento) y sin datos de clientes.
"""
from __future__ import annotations

import csv
import io
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from .db import fila, filas

r = APIRouter()
ROLES_VENTA = ("vendedor", "supervisor", "jefe_ventas", "coordinador")
MESES = ["", "Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


def _mes_sig(d: date) -> date:
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def _meses_transcurridos(anio: int) -> int:
    hoy = date.today()
    if anio < hoy.year:
        return 12
    return max(hoy.month - 1 + (hoy.day / 30.0), 1) if anio == hoy.year else 1


def _personas(alc: list[int] | None, anio: int) -> list[dict]:
    """Quienes registran ventas: tienen alguna venta creada o instalada ese año (o son vendedores activos)."""
    ini, fin = date(anio, 1, 1), date(anio + 1, 1, 1)
    filtro = "" if alc is None else f" AND p.id IN ({','.join(str(int(i)) for i in alc) or '0'})"
    return [dict(x) for x in filas(
        "SELECT p.id, p.nombre, p.rol, p.activo FROM iw_crm_personal p WHERE p.interno=0 AND (p.id IN (SELECT DISTINCT vendedor_id FROM iw_erp_ventas "
        f"WHERE vendedor_id IS NOT NULL AND (creado>=:i AND creado<:f OR instalado>=:i AND instalado<:f)) OR (p.rol='vendedor' AND p.activo=1)){filtro} ORDER BY p.nombre",
        i=ini, f=fin)]


def _cifras(ids: list[int], anio: int) -> dict[int, dict]:
    """Por persona: ventas del año (registradas, instaladas, anuladas), por mes, y sus clientes del año (pagan o no)."""
    from . import reportes
    if not ids:
        return {}
    ini, fin = date(anio, 1, 1), date(anio + 1, 1, 1)
    lst = ",".join(str(int(i)) for i in ids)
    out = {i: {"reg": 0, "inst": 0, "anul": 0, "monto": 0.0, "mes": [0] * 13, "clientes": [], "nunca": 0, "dejo": 0, "al_dia": 0,
               "activos": 0, "perdidos": 0} for i in ids}
    for x in filas("SELECT v.vendedor_id id, SUM(v.creado>=:i AND v.creado<:f) reg, SUM(v.estado='instalada' AND v.instalado>=:i AND v.instalado<:f) inst, "
                   "SUM(v.estado='anulada' AND v.anulado>=:i AND v.anulado<:f) anul, "
                   "SUM(IF(v.estado='instalada' AND v.instalado>=:i AND v.instalado<:f, COALESCE(NULLIF(v.precio,0), pf.costo, 0), 0)) monto "
                   f"FROM iw_erp_ventas v LEFT JOIN perfiles pf ON pf.id=v.perfil_id WHERE v.vendedor_id IN ({lst}) GROUP BY v.vendedor_id", i=ini, f=fin):
        o = out[int(x["id"])]
        o.update(reg=int(x["reg"] or 0), inst=int(x["inst"] or 0), anul=int(x["anul"] or 0), monto=float(x["monto"] or 0))
    for x in filas("SELECT vendedor_id id, MONTH(instalado) m, COUNT(*) n FROM iw_erp_ventas WHERE estado='instalada' AND instalado>=:i AND instalado<:f "
                   f"AND vendedor_id IN ({lst}) GROUP BY vendedor_id, MONTH(instalado)", i=ini, f=fin):
        out[int(x["id"])]["mes"][int(x["m"])] = int(x["n"])
    for c in reportes.nuevos_sin_pagar(ids, desde=ini, hasta=min(fin, _mes_sig(date.today()))):
        o = out.get(int(c["vendedor_id"] or 0))
        if not o:
            continue
        o["clientes"].append(c)
        o[{"Nunca pagó": "nunca", "Dejó de pagar": "dejo", "Al día": "al_dia"}[c["situacion"]]] += 1
        o["activos" if c["est_cli"] == "ACTIVO" else "perdidos"] += 1
    return out


def _veredicto(o: dict, prom_equipo: float, moro_equipo: float = 25.0) -> tuple[str, str, list[str]]:
    """«Rinde», «Regular» o «No rinde», con los motivos."""
    motivos = []
    n_cli = len(o["clientes"])
    moro = (o["nunca"] + o["dejo"]) * 100 / n_cli if n_cli else 0
    rel = o["prom"] / prom_equipo if prom_equipo else 1
    puntos = 0
    if rel >= 1:
        puntos += 2
        motivos.append(f"vende {o['prom']:.1f} al mes, sobre el promedio del grupo ({prom_equipo:.1f})")
    elif rel >= 0.6:
        puntos += 1
        motivos.append(f"vende {o['prom']:.1f} al mes, algo bajo el promedio ({prom_equipo:.1f})")
    else:
        motivos.append(f"vende {o['prom']:.1f} al mes, muy bajo el promedio ({prom_equipo:.1f})")
    if n_cli < 5:
        puntos += 1
        motivos.append(f"tiene pocos clientes ({n_cli}) para medir si pagan")
    else:
        if moro <= moro_equipo * 0.8:
            puntos += 2
            motivos.append(f"sus clientes pagan bien ({moro:.0f}% morosos; el grupo tiene {moro_equipo:.0f}%)")
        elif moro <= moro_equipo * 1.2:
            puntos += 1
            motivos.append(f"{moro:.0f}% de sus clientes no pagan, parecido al grupo ({moro_equipo:.0f}%)")
        else:
            motivos.append(f"muchos clientes no pagan ({moro:.0f}% morosos; el grupo tiene {moro_equipo:.0f}%)")
    if o["tend"] < -0.4 and o["ant3"] >= 3:
        puntos -= 1
        motivos.append("viene bajando en los últimos 3 meses")
    elif o["tend"] > 0.25 and o["ult3"] >= 3:
        motivos.append("viene subiendo en los últimos 3 meses")
    if puntos >= 4:
        return "Rinde", "v", motivos
    if puntos >= 2:
        return "Regular", "a", motivos
    return "No rinde", "r", motivos


def _armar(alc, anio: int) -> tuple[list[dict], float]:
    gente = _personas(alc, anio)
    cif = _cifras([int(g["id"]) for g in gente], anio)
    hoy = date.today()
    en_curso = anio == hoy.year
    m_hoy = hoy.month if en_curso else 12
    m_fin = m_hoy - 1 if en_curso else 12  # último mes completo
    for g in gente:
        o = cif.get(int(g["id"])) or {}
        g.update(o)
        # promedio sobre los meses en que estuvo vendiendo (desde su primera venta del año), no sobre todo el año
        con = [m for m in range(1, 13) if g["mes"][m]]
        if con:
            ult_m = m_hoy if g["activo"] else max(con)
            meses = (ult_m - con[0]) + (hoy.day / 30.0 if (en_curso and ult_m == m_hoy) else 1)
            g["prom"] = round(g.get("inst", 0) / max(meses, 1), 2)
        else:
            g["prom"] = 0.0
        ult = sum(g["mes"][max(m_fin - 2, 1):m_fin + 1]) if m_fin >= 1 else 0
        ant = sum(g["mes"][max(m_fin - 5, 1):max(m_fin - 2, 1)]) if m_fin >= 4 else 0
        g["ult3"], g["ant3"] = ult, ant
        g["tend"] = ((ult - ant) / ant) if ant else (1 if ult else 0)
        n_cli = len(g.get("clientes") or [])
        g["n_cli"] = n_cli
        g["p_moro"] = round((g["nunca"] + g["dejo"]) * 100 / n_cli, 1) if n_cli else 0.0
        g["mes_actual"] = g["mes"][hoy.month] if anio == hoy.year else 0
    # el grupo de comparación: quienes venden de verdad (5 o más instaladas en el año)
    ref = [g for g in gente if g.get("inst", 0) >= 5]
    prom = (sum(g["prom"] for g in ref) / len(ref)) if ref else 0
    nc = sum(g["n_cli"] for g in ref)
    moro = (sum(g["nunca"] + g["dejo"] for g in ref) * 100 / nc) if nc else 25.0
    for g in gente:
        if (g.get("rol") or "") in ROLES_VENTA:
            g["ver"], g["color"], g["motivos"] = _veredicto(g, prom, moro)
        else:
            g["ver"], g["color"], g["motivos"] = "Apoyo", "g", [f"su rol es {(g.get('rol') or 'sin rol').replace('_', ' ')}: registra ventas de apoyo, no se evalúa"]
    return gente, prom


def _ctx_base(anio: int) -> dict:
    hoy = date.today()
    return {"anio": anio, "anios": list(range(hoy.year, hoy.year - 4, -1)), "meses_txt": MESES, "titulo": "Rendimiento de vendedores"}


def _anio(v: int) -> int:
    hoy = date.today()
    return v if 2019 < v <= hoy.year else hoy.year


@r.get("/erp/rendimiento", response_class=HTMLResponse)
def lista(request: Request, anio: int = 0, orden: str = "inst"):
    from . import reportes
    from .main import pagina
    op = getattr(request.state, "op", None)
    anio = _anio(anio)
    alc = reportes.alcance_ventas(op)
    gente, prom = _armar(alc, anio)
    claves = {"inst": lambda g: -g.get("inst", 0), "moro": lambda g: -g["p_moro"], "nombre": lambda g: g["nombre"],
              "ver": lambda g: ({"No rinde": 0, "Regular": 1, "Rinde": 2}[g["ver"]], -g.get("inst", 0)), "mes": lambda g: -g["mes_actual"]}
    fk = claves.get(orden, claves["inst"])
    gente.sort(key=lambda g: (not g["activo"], fk(g)))
    tot = {k: sum(g.get(k, 0) for g in gente) for k in ("reg", "inst", "anul", "nunca", "dejo", "al_dia", "n_cli", "mes_actual")}
    from . import acceso
    return pagina(request, "rend_lista.html", gente=gente, prom=prom, tot=tot, orden=orden,
                  alcance="todos" if alc is None else "tu equipo", exportar=acceso.puede_permiso(op, "crm/rendimiento/exportar"),
                  conteo={v: sum(1 for g in gente if g["ver"] == v and g["activo"] and g.get("inst")) for v in ("Rinde", "Regular", "No rinde")},
                  **_ctx_base(anio))


def _detalle(request: Request, pid: int, anio: int, propio: bool):
    from . import acceso, reportes
    from .main import pagina
    op = getattr(request.state, "op", None)
    anio = _anio(anio)
    alc = reportes.alcance_ventas(op)
    if not propio and alc is not None and pid not in alc:
        return pagina(request, "rend_detalle.html", error="Esa persona no está a tu cargo.", **_ctx_base(anio))
    grupo = None if alc is None else alc
    gente, prom = _armar(grupo if not propio else [pid], anio)
    if propio:  # se compara con toda la fuerza de ventas (sin nombres)
        todos, prom = _armar(None, anio)
        g = next((x for x in todos if int(x["id"]) == pid), None)
    else:
        g = next((x for x in gente if int(x["id"]) == pid), None)
    if not g:
        per = fila("SELECT id, nombre, rol FROM iw_crm_personal WHERE id=:i", i=pid)
        return pagina(request, "rend_detalle.html", error=f"{per['nombre'] if per else 'Esta persona'} no tiene ventas registradas en {anio}.",
                      **_ctx_base(anio))
    ver_clientes = True  # el vendedor ve nombre y DNI de sus clientes; el enlace a la ficha solo con acceso a Clientes
    enlace = acceso.puede_permiso(op, "clientes/usuarios/menu")
    prom_mes = [0.0] * 13
    con = [x for x in gente if x.get("inst")]
    if con and not propio:
        for m in range(1, 13):
            prom_mes[m] = round(sum(x["mes"][m] for x in con) / len(con), 1)
    clientes = sorted(g["clientes"], key=lambda c: ({"Nunca pagó": 0, "Dejó de pagar": 1, "Al día": 2}[c["situacion"]], -(float(c["deuda"] or 0))))
    return pagina(request, "rend_detalle.html", g=g, prom=prom, prom_mes=prom_mes, propio=propio, ver_clientes=ver_clientes, enlace=enlace, clientes=clientes,
                  hoy=date.today(), **_ctx_base(anio))


@r.get("/erp/rendimiento/yo", response_class=HTMLResponse)
def mio(request: Request, anio: int = 0):
    from .main import pagina
    op = getattr(request.state, "op", None)
    me = fila("SELECT id FROM iw_crm_personal WHERE operador_id=:o AND interno=0 AND activo=1", o=int(op["id"])) if op else None
    if not me:
        return pagina(request, "rend_detalle.html", error="Tu usuario no está vinculado a una ficha de Personal con ventas.", **_ctx_base(_anio(anio)))
    return _detalle(request, int(me["id"]), anio, True)


@r.get("/erp/rendimiento/{pid:int}", response_class=HTMLResponse)
def detalle(request: Request, pid: int, anio: int = 0):
    return _detalle(request, pid, anio, False)


@r.get("/erp/rendimiento.csv")
def lista_csv(request: Request, anio: int = 0):
    from . import reportes
    anio = _anio(anio)
    gente, prom = _armar(reportes.alcance_ventas(getattr(request.state, "op", None)), anio)
    b = io.StringIO()
    w = csv.writer(b, delimiter=";")
    w.writerow(["Vendedor", "Rol", "Registradas", "Instaladas", "Anuladas", "Promedio mensual", "Este mes", "Últimos 3 meses", "3 meses anteriores",
                "Clientes del año", "Al día", "Dejaron de pagar", "Nunca pagaron", "% morosos", "Perdidos hoy", "Veredicto", "Motivos"])
    for g in gente:
        w.writerow([g["nombre"], g["rol"], g.get("reg", 0), g.get("inst", 0), g.get("anul", 0), f"{g['prom']:.2f}", g["mes_actual"], g["ult3"], g["ant3"],
                    g["n_cli"], g.get("al_dia", 0), g.get("dejo", 0), g.get("nunca", 0), f"{g['p_moro']:.1f}", g.get("perdidos", 0), g["ver"], "; ".join(g["motivos"])])
    return Response("﻿" + b.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="rendimiento_vendedores_{anio}.csv"'})
