"""Finanzas (resto de submenús de MikroWISP): Pagos masivos, Otros Ingresos & Egresos,
Reportes de pago (portal), Estadísticas, y acciones sobre facturas/pagos (anular factura,
eliminar pago, factura libre)."""
import csv
import io
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import text

from . import crud, pagos
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
         "Noviembre", "Diciembre"]


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    q = (sep + "ok=" + quote(ok)) if ok else ((sep + "error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


def _op(request):
    return int(request.state.op["id"])


# ---------------------------------------------------------------- Estadísticas
_ANOS = [0.0, []]


def _anos_pagos() -> list:
    """Años con pagos (selector de Estadísticas): recorre todas las operaciones, se guarda 1 hora."""
    import time as _t
    if _t.time() - _ANOS[0] > 3600 or not _ANOS[1]:
        _ANOS[1] = [x["a"] for x in filas("SELECT DISTINCT YEAR(fecha_pago) a FROM operaciones WHERE fecha_pago>'2000-01-01' ORDER BY a DESC")]
        _ANOS[0] = _t.time()
    if date.today().year not in _ANOS[1]:
        _ANOS[1] = [date.today().year] + _ANOS[1]
    return _ANOS[1]
def _curva_corte23(ano: int, pop: int) -> list:
    """Cuadre de cobranza con corte al 23 (pestaña «Curva corte 23» de Estadísticas).
    Por mes: cobrado del mes, cobrado del 1 al 23, cola (24 a fin de mes) y la proyección
    = cola del mes anterior + cobrado al 23 del mes, que es la cobranza de un ciclo del 24 al 23.
    Se compara con el mes real y con lo facturado del ciclo (recibos del 20 del mes anterior al 19)."""
    hoy = date.today()
    p = {"d": f"{ano - 1}-12-01", "h": f"{ano + 1}-01-01", "fd": f"{ano - 1}-12-20", "fh": f"{ano}-12-20"}
    co = cf = ""
    if pop:
        co = "AND EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=o.idcliente AND s.nodo=:pop)"
        cf = "AND EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=f.idcliente AND s.nodo=:pop)"
        p["pop"] = pop
    cob = {(int(x["a"]), int(x["m"])): x for x in filas(
        "SELECT YEAR(o.fecha_pago) a, MONTH(o.fecha_pago) m, SUM(o.cobrado) tot, "
        "SUM(CASE WHEN DAY(o.fecha_pago)<=23 THEN o.cobrado ELSE 0 END) h23 FROM operaciones o "
        f"WHERE o.fecha_pago>=:d AND o.fecha_pago<:h {co} GROUP BY a, m", **p)}
    fac = {}
    for x in filas("SELECT YEAR(f.emitido) a, MONTH(f.emitido) m, DAY(f.emitido)>=20 sig, SUM(f.total) t FROM facturas f "
                   f"WHERE f.emitido>=:fd AND f.emitido<:fh AND f.estado<>'anulado' {cf} GROUP BY a, m, sig", **p):
        a, m = int(x["a"]), int(x["m"])
        if int(x["sig"]):
            a, m = (a + 1, 1) if m == 12 else (a, m + 1)
        fac[(a, m)] = fac.get((a, m), Decimal(0)) + Decimal(x["t"] or 0)

    def _d(k, c):
        return Decimal((cob.get(k) or {}).get(c) or 0)
    ant = (ano - 1, 12)
    cola_ant = _d(ant, "tot") - _d(ant, "h23")
    lista, proy_ant = [], None
    for m in range(1, 13):
        k = (ano, m)
        futuro = (ano, m) > (hoy.year, hoy.month)
        abierto = (ano, m) == (hoy.year, hoy.month)
        tot, h23 = _d(k, "tot"), _d(k, "h23")
        x = {"n": m, "mes": MESES[m] + (" (en curso)" if abierto else ""), "cobrado": None, "h23": None, "cola": None,
             "proy": None, "dif": "", "dif_pct": "", "crec": "", "fact": fac.get(k), "cumpl": ""}
        if not futuro:
            x["h23"] = h23
            x["proy"] = cola_ant + h23
            if not abierto:
                x["cobrado"], x["cola"] = tot, tot - h23
                dif = x["proy"] - tot
                x["dif"] = _sig(dif)
                x["dif_pct"] = f"{float(dif / tot * 100):+.1f}%" if tot else ""
            if proy_ant is not None:
                x["crec"] = _sig(x["proy"] - proy_ant)
            if x["fact"]:
                x["cumpl"] = f"{float(x['proy'] / x['fact'] * 100):.1f}%"
            proy_ant = x["proy"]
            cola_ant = tot - h23
        for c in ("cobrado", "h23", "cola", "proy", "fact"):
            x[c + "_t"] = "" if x[c] is None else f"S/. {float(x[c]):,.2f}"
        lista.append(x)
    return lista


def _s(v) -> str:
    return f"S/. {float(v):,.2f}"


def _total_curva(lista) -> dict:
    """Fila TOTAL de «Curva corte 23»: suma los meses cerrados (real, cola y la diferencia), y todos los meses con dato en lo demás."""
    cerr = [x for x in lista if x["cobrado"] is not None]
    con = [x for x in lista if x["proy"] is not None]
    real, proy_c = sum((x["cobrado"] for x in cerr), Decimal(0)), sum((x["proy"] for x in cerr), Decimal(0))
    proy, h23 = sum((x["proy"] for x in con), Decimal(0)), sum((x["h23"] for x in con), Decimal(0))
    fact = sum((x["fact"] or Decimal(0) for x in con), Decimal(0))
    t = {"mes": "TOTAL", "cobrado_t": _s(real), "h23_t": _s(h23), "cola_t": _s(sum((x["cola"] for x in cerr), Decimal(0))),
         "proy_t": _s(proy), "fact_t": _s(fact) if fact else "", "cumpl": f"{float(proy / fact * 100):.1f}%" if fact else ""}
    if cerr:
        t["dif"] = _sig(proy_c - real)
        t["dif_pct"] = f"{float((proy_c - real) / real * 100):+.1f}%" if real else ""
    return t


def _sig(v) -> str:
    color = "#00acac" if v >= 0 else "#ff5b57"
    return f'<span style="color:{color}">{"+" if v >= 0 else "-"}S/. {abs(float(v)):,.2f}</span>'


def _svg_curva(lista) -> str:
    """Gráfico de líneas: cobrado real del mes, proyección del ciclo 24 al 23 y facturado del ciclo."""
    series = [("cobrado", "Cobrado real del mes", "#348fe2"), ("proy", "Proyección ciclo 24 al 23", "#f59c1a"),
              ("fact", "Facturado del ciclo", "#00acac")]
    return _svg_lineas(lista, series, {"cobrado", "proy"},
                       "Proyección = lo cobrado del 24 a fin del mes anterior + lo cobrado del 1 al 23 del mes (ciclo del 24 al 23). "
                       "El mes en curso va con punto hueco porque aún no cierra. Facturado del ciclo = recibos emitidos del 20 del mes anterior al 19 del mes. "
                       "Pasa el mouse por un punto para ver el monto.")


def _svg_lineas(lista, series, huecos, nota) -> str:
    """Gráfico de líneas por mes (una línea por serie, tooltip en cada punto). Las series en «huecos» marcan el mes en curso con punto hueco."""
    vals = [float(x[k]) for x in lista for k, _, _ in series if x.get(k)]
    if not vals:
        return '<p style="color:#707478">Sin pagos en este año.</p>'
    bajo, alto = min(vals), max(vals)
    margen = max((alto - bajo) * 0.15, alto * 0.02, 1)
    lo, hi = max(0.0, bajo - margen), alto + margen
    W, H, L, T, B = 1000, 280, 70, 12, 30
    ancho = (W - L - 10) / 12

    def X(i):
        return L + ancho * (i + 0.5)

    def Y(v):
        return T + (H - T - B) * (1 - (v - lo) / (hi - lo))
    paso = 10 ** max(0, len(str(int(hi - lo))) - 1)
    if (hi - lo) / paso < 3:
        paso //= 2 or 1
    g = []
    v = (int(lo // paso) + 1) * paso
    while v < hi:
        g.append(f'<line x1="{L}" x2="{W - 10}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#e6e8eb"/>'
                 f'<text x="{L - 6}" y="{Y(v) + 4:.1f}" text-anchor="end" font-size="11" fill="#707478">PEN {v:,}</text>')
        v += paso
    for i, x in enumerate(lista):
        g.append(f'<text x="{X(i):.1f}" y="{H - 8}" text-anchor="middle" font-size="11" fill="#707478">{x["mes"].split(" ")[0][:3]}</text>')
    for k, nombre, color in series:
        pts = [(X(i), Y(float(x[k])), x) for i, x in enumerate(lista) if x.get(k)]
        if len(pts) > 1:
            g.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="' + " ".join(f"{a:.1f},{b:.1f}" for a, b, _ in pts) + '"/>')
        for a, b, x in pts:
            hueco = k in huecos and bool(x.get("abierto_" + k, "en curso" in x["mes"]))
            g.append(f'<g><title>{x["mes"]} · {nombre}: S/. {float(x[k]):,.2f}</title><circle cx="{a:.1f}" cy="{b:.1f}" r="12" fill="transparent"/>'
                     f'<circle cx="{a:.1f}" cy="{b:.1f}" r="4.5" fill="{"#fff" if hueco else color}" '
                     f'stroke="{color if hueco else "#fff"}" stroke-width="2"/></g>')
    ley = "".join(f'<span><i style="background:{c}"></i>{n}</span>' for _, n, c in series)
    return (f'<div class="es-ley">{ley}</div><svg viewBox="0 0 {W} {H}" style="width:100%;height:auto;max-height:320px">{"".join(g)}</svg>'
            f'<p class="es-nota">{nota}</p>')


def _por_mes(ano: int, pop: int, medida: str) -> dict:
    """{mes: monto} del año: cobrado del mes calendario, o la cobranza del ciclo 24 al 23 (medida «ciclo»)."""
    if medida == "ciclo":
        return {x["n"]: x["proy"] for x in _curva_corte23(ano, pop) if x["proy"] is not None}
    co, p = "", {"d": f"{ano}-01-01", "h": f"{ano + 1}-01-01"}
    if pop:
        co = "AND EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=o.idcliente AND s.nodo=:pop)"
        p["pop"] = pop
    return {int(x["m"]): Decimal(x["t"] or 0) for x in filas(
        f"SELECT MONTH(o.fecha_pago) m, SUM(o.cobrado) t FROM operaciones o WHERE o.fecha_pago>=:d AND o.fecha_pago<:h {co} GROUP BY m", **p)}


def _pct(a, b) -> str:
    if a is None or not b:
        return ""
    v = float((a - b) / b * 100)
    return f'<span style="color:{"#00acac" if v >= 0 else "#ff5b57"}">{v:+.1f}%</span>'


def _comparar_anos(ano: int, ano2: int, pop: int, medida: str) -> list:
    """Filas de la pestaña «Comparar años»: mes a mes y acumulado del año (solo los meses que ya tiene el año principal)."""
    hoy = date.today()
    a, b = _por_mes(ano, pop, medida), _por_mes(ano2, pop, medida)
    lista, acum_a, acum_b = [], Decimal(0), Decimal(0)
    for m in range(1, 13):
        va, vb = a.get(m), b.get(m)
        x = {"n": m, "mes": MESES[m] + (" (en curso)" if (hoy.year, hoy.month) in ((ano, m), (ano2, m)) else ""), "a": va, "b": vb,
             "abierto_a": (ano, m) == (hoy.year, hoy.month),
             "abierto_b": (ano2, m) == (hoy.year, hoy.month)}
        x["a_t"] = "" if va is None else f"S/. {float(va):,.2f}"
        x["b_t"] = "" if vb is None else f"S/. {float(vb):,.2f}"
        x["dif"] = _sig(va - vb) if va is not None and vb is not None else ""
        x["crec"] = _pct(va, vb)
        if va is not None:
            acum_a += va
            acum_b += vb or 0
            x["acum_a"], x["acum_b"] = f"S/. {float(acum_a):,.2f}", f"S/. {float(acum_b):,.2f}"
            x["acum_crec"] = _pct(acum_a, acum_b)
        else:
            x["acum_a"] = x["acum_b"] = x["acum_crec"] = ""
        lista.append(x)
    con = [x for x in lista if x["a"] is not None]
    ta = sum((x["a"] for x in con), Decimal(0))
    tb = sum((x["b"] or Decimal(0) for x in con), Decimal(0))
    total = {"mes": "TOTAL" if len(con) == 12 else f"TOTAL ({len(con)} meses)", "a_t": _s(ta), "b_t": _s(tb),
             "dif": _sig(ta - tb) if con else "", "crec": _pct(ta, tb)}
    return lista, total


@r.get("/finanzas/estadisticas")
def estadisticas(request: Request, ano: int = 0, pop: int = 0, vista: str = "", ano2: int = 0, medida: str = ""):
    ano = ano or date.today().year
    vista = vista if vista in ("curva", "comparar") else ""
    ano2 = ano2 or ano - 1
    medida = "ciclo" if medida == "ciclo" else "mes"
    anos = _anos_pagos()
    pops = filas("SELECT id, nodo FROM server ORDER BY id")
    # como MikroWISP: filtros arriba (se aplican al cambiar), pestañas, gráfico y luego la tabla; los filtros valen para ambas pestañas
    form = (f'<form class="es-f{" c4" if vista == "comparar" else ""}" onchange="this.submit()"><input type="hidden" name="vista" value="{vista}"><div><label>Router</label>'
            '<select class="f" name="pop"><option value="0">Todos los Router</option>' +
            "".join(f'<option value="{x["id"]}" {"selected" if x["id"] == pop else ""}>{x["nodo"]}</option>' for x in pops) +
            '</select></div><div><label>Año</label><select class="f" name="ano">' +
            "".join(f'<option {"selected" if a == ano else ""}>{a}</option>' for a in anos) + "</select></div>" +
            ((f'<div><label>Comparar con</label><select class="f" name="ano2">' +
              "".join(f'<option {"selected" if a == ano2 else ""}>{a}</option>' for a in sorted(set(anos) | {ano2}, reverse=True)) +
              '</select></div><div><label>Medida</label><select class="f" name="medida">'
              f'<option value="mes" {"selected" if medida == "mes" else ""}>Cobrado del mes (1 a fin)</option>'
              f'<option value="ciclo" {"selected" if medida == "ciclo" else ""}>Ciclo del 24 al 23</option></select></div>')
             if vista == "comparar" else "") + "</form>")
    q = f"ano={ano}&pop={pop}"
    tabs = ('<div class="es-tabs">'
            f'<a href="/finanzas/estadisticas?{q}" class="{"" if vista else "on"}">Cobrado por mes</a>'
            f'<a href="/finanzas/estadisticas?{q}&vista=curva" class="{"on" if vista == "curva" else ""}">Curva corte 23 (proyección)</a>'
            f'<a href="/finanzas/estadisticas?{q}&vista=comparar" class="{"on" if vista == "comparar" else ""}">Comparar años</a></div>')
    estilo = (('<style>.es-f{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin-bottom:16px;max-width:none}.es-f label{display:block;margin-bottom:6px}.es-f .f{width:100%}'
              '.es-f>div:last-child .f{max-width:260px}.es-g{height:300px;margin:0 0 20px 70px}.es-p{position:relative;height:220px}.es-y{position:absolute;left:0;right:0;border-top:1px solid #e6e8eb}'
              '.es-y span{position:absolute;left:-70px;top:-8px;font-size:11px;color:#707478;width:64px;text-align:right}.es-bs{position:absolute;inset:0;display:flex}'
              '.es-b{flex:1;position:relative}.es-bar{position:absolute;bottom:0;left:30%;width:40%;background:#348fe2}'
              '.es-m{position:absolute;top:100%;left:50%;transform:translate(-50%,8px) rotate(-90deg);transform-origin:center;font-size:11px;color:#707478;white-space:nowrap;margin-top:22px}'
              '.es-f.c4{grid-template-columns:2fr 1fr 1fr 1fr}.es-f.c4>div .f{max-width:none}'
              '@media(max-width:700px){.es-f,.es-f.c4{grid-template-columns:1fr}}</style>') +
              '<style>.es-tabs{display:flex;gap:4px;border-bottom:1px solid #e6e8eb;margin:0 0 16px}.es-tabs a{padding:8px 16px;color:#707478;'
              'text-decoration:none;border-bottom:2px solid transparent;margin-bottom:-1px}.es-tabs a.on{color:#348fe2;border-bottom-color:#348fe2;font-weight:600}'
              '.es-ley{display:flex;gap:18px;flex-wrap:wrap;font-size:12px;margin-bottom:6px}.es-ley i{display:inline-block;width:14px;height:3px;margin-right:6px;vertical-align:middle}'
              '.es-nota{font-size:11px;color:#707478;margin:4px 0 16px}</style>')
    if vista == "comparar":
        comp, total = _comparar_anos(ano, ano2, pop, medida)
        nom = "Cobrado del mes" if medida == "mes" else "Ciclo 24 al 23"
        nota = (f"{nom}: {ano} contra {ano2}. Crecimiento = cuánto subió o bajó {ano} respecto de {ano2}. El acumulado suma solo los meses que ya tiene {ano}, "
                "para comparar el mismo tramo del año. El mes en curso va con punto hueco porque aún no cierra. Pasa el mouse por un punto para ver el monto.")
        return _pagina(request, "lista.html", titulo="RESUMEN DE TRANSACCIONES", pk="n", filas=comp, total=total,
                       arriba=form + tabs + _svg_lineas(comp, [("a", str(ano), "#348fe2"), ("b", str(ano2), "#f59c1a")], {"a", "b"}, nota) + estilo,
                       columnas=[("n", "#", ""), ("mes", "Mes", ""), ("a_t", f"{nom} {ano}", ""), ("b_t", f"{nom} {ano2}", ""),
                                 ("dif", "Diferencia", "html"), ("crec", "Crecimiento %", "html"), ("acum_a", f"Acumulado {ano}", ""),
                                 ("acum_b", f"Acumulado {ano2}", ""), ("acum_crec", "Crec. acumulado %", "html")])
    if vista == "curva":
        curva = _curva_corte23(ano, pop)
        return _pagina(request, "lista.html", titulo="RESUMEN DE TRANSACCIONES", pk="n", filas=curva, total=_total_curva(curva),
                       arriba=form + tabs + _svg_curva(curva) + estilo,
                       columnas=[("n", "#", ""), ("mes", "Mes", ""), ("cobrado_t", "Cobrado del mes", ""), ("h23_t", "Cobrado al 23", ""),
                                 ("cola_t", "Cola (24 a fin)", ""), ("proy_t", "Proyección ciclo 24 al 23", ""),
                                 ("dif", "Proyección vs real", "html"), ("dif_pct", "Dif. %", ""), ("crec", "Crecimiento vs mes ant.", "html"),
                                 ("fact_t", "Facturado del ciclo", ""), ("cumpl", "Cobrado / facturado", "")])
    cond_o, cond_g, p = "", "", {"a": ano, "d": f"{ano}-01-01", "h": f"{ano + 1}-01-01"}
    if pop:
        cond_o = "AND EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=o.idcliente AND s.nodo=:pop)"
        cond_g = "AND g.idnodo=:pop"
        p["pop"] = pop
    cob = {r_["m"]: r_ for r_ in filas(f"SELECT MONTH(o.fecha_pago) m, SUM(o.cobrado) cobrado, SUM(o.comision) comision, COUNT(*) n "
                                        f"FROM operaciones o WHERE o.fecha_pago>=:d AND o.fecha_pago<:h {cond_o} GROUP BY m", **p)}
    gas = {r_["m"]: r_ for r_ in filas(f"SELECT MONTH(g.fecha) m, SUM(CASE WHEN g.tipo='ingreso' THEN g.monto ELSE 0 END) ing, "
                                        f"SUM(CASE WHEN g.tipo<>'ingreso' THEN g.monto ELSE 0 END) egr FROM gastos g "
                                        f"WHERE YEAR(g.fecha)=:a {cond_g} GROUP BY m", **p)}
    lista = []
    for m in range(1, 13):
        c, g = cob.get(m, {}), gas.get(m, {})
        x = {"n": m, "mes": MESES[m], "cobrado": Decimal(c.get("cobrado") or 0), "comision": Decimal(c.get("comision") or 0),
             "ingresos": Decimal(g.get("ing") or 0), "egresos": Decimal(g.get("egr") or 0), "total_op": int(c.get("n") or 0)}
        x["bruto"] = x["cobrado"] + x["ingresos"]
        x["neto"] = x["bruto"] - x["comision"] - x["egresos"]
        lista.append(x)
    tope = max([float(x["cobrado"]) for x in lista] + [1])
    paso = 25000 if tope > 50000 else (10000 if tope > 20000 else (5000 if tope > 5000 else 1000))
    techo = paso * (int(tope // paso) + 1)
    lineas = "".join(f'<div class="es-y" style="bottom:{int(220 * v / techo)}px"><span>PEN {v}</span></div>' for v in range(0, techo + 1, paso))
    barras = "".join(f'<div class="es-b"><div class="es-bar" title="{x["mes"]}: S/. {x["cobrado"]:,.2f}" style="height:{int(220 * float(x["cobrado"]) / techo)}px"></div>'
                     f'<span class="es-m">{x["mes"]}</span></div>' for x in lista)
    arriba = form + tabs + f'<div class="es-g"><div class="es-p">{lineas}<div class="es-bs">{barras}</div></div></div>' + estilo
    total = {"mes": "TOTAL", "total_op": sum(x["total_op"] for x in lista),
             **{k: _s(sum((x[k] for x in lista), Decimal(0))) for k in ("cobrado", "comision", "ingresos", "egresos", "bruto", "neto")}}
    return _pagina(request, "lista.html", titulo="RESUMEN DE TRANSACCIONES", pk="n", filas=lista, arriba=arriba, total=total,
                   columnas=[("n", "#", ""), ("mes", "Mes", ""), ("cobrado", "Cobrado", "soles"), ("comision", "Comisión", "soles"),
                             ("ingresos", "Ingresos", "soles"), ("egresos", "Egresos", "soles"), ("total_op", "Total Op.", "num"),
                             ("bruto", "Bruto", "soles"), ("neto", "Neto", "soles")])


# ---------------------------------------------------------------- Otros ingresos & egresos
def _campos_gasto():
    pops = [("0", "")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    provs = [("0", "")] + [(str(x["id"]), x["proveedor"]) for x in filas("SELECT id, proveedor FROM proveedores ORDER BY proveedor")]
    pops[0] = ("0", "Todos")
    provs[0] = ("0", "Ninguno")
    rec = [("0", "Una sola vez"), ("1", "Diario (Todos los días)"), ("2", "Diario (Lunes - Viernes)"), ("3", "Diario (Lunes -Sábado)"),
           ("4", "Mensual (Según la Fecha de registro)"), ("5", "Anual (Misma Fecha de registro)")]
    return [("", [Campo("tipo", "Tipo", "select", [("ingreso", "Ingreso"), ("egreso", "Egreso")]),
                            Campo("idnodo", "Router", "select", pops), Campo("fecha", "Fecha", "fecha", requerido=True),
                            Campo("monto", "Monto", "numero", requerido=True), Campo("proveedor", "Proveedor", "select", provs),
                            Campo("recurrente", "Recurrente", "select", rec), Campo("referencia", "Referencia", ayuda=""),
                            Campo("adjunto", "Archivo(s) Adjunto(s)", "archivo"),
                            Campo("descripcion", "Detalles", "area", placeholder="Ingrese mas detalles")])]


@r.get("/finanzas/ingresos-egresos")
def gastos(request: Request, tipo: str = "", operador: int = 0, router: int = 0, desde: str = "", hasta: str = ""):
    d_, h_ = _rango_mes(desde, hasta)
    conds, p = ["g.fecha BETWEEN :d AND :h"], {"d": d_, "h": h_}
    if tipo:
        conds.append("g.tipo=:t"); p["t"] = tipo
    if operador:
        conds.append("g.idadmin=:o"); p["o"] = operador
    if router:
        conds.append("g.idnodo=:r"); p["r"] = router
    cond = " AND ".join(conds)
    lista = filas(f"SELECT g.id, g.referencia, g.fecha, g.monto, g.tipo, pv.proveedor, l.username operador, sv.nodo router, "
                  f"g.descripcion FROM gastos g LEFT JOIN proveedores pv ON pv.id=g.proveedor LEFT JOIN login l ON l.id=g.idadmin "
                  f"LEFT JOIN server sv ON sv.id=g.idnodo WHERE {cond} ORDER BY g.fecha DESC, g.id DESC LIMIT 500", **p)
    for x in lista:
        x["tipo_color"] = "#00acac" if x["tipo"] == "ingreso" else "#ff5b57"
        x["tipo"] = (x["tipo"] or "").upper()
    tj = fila("SELECT COALESCE(SUM(CASE WHEN tipo='ingreso' AND fecha=CURDATE() THEN monto END),0) ih, "
              "COALESCE(SUM(CASE WHEN tipo='ingreso' AND fecha BETWEEN :d AND :h THEN monto END),0) i_, "
              "COALESCE(SUM(CASE WHEN tipo<>'ingreso' AND fecha=CURDATE() THEN monto END),0) eh, "
              "COALESCE(SUM(CASE WHEN tipo<>'ingreso' AND fecha BETWEEN :d AND :h THEN monto END),0) e_ FROM gastos", d=d_, h=h_)
    sol = lambda v: f"S/. {Decimal(v or 0):,.2f}"  # noqa: E731
    tarjetas = [{"titulo": "Total ingresos hoy", "valor": sol(tj["ih"]), "clase": "bg-teal", "icono": "fa-solid fa-globe"},
                {"titulo": "Total ingresos", "valor": sol(tj["i_"]), "clase": "bg-teal", "icono": "fa-solid fa-globe"},
                {"titulo": "Total egresos hoy", "valor": sol(tj["eh"]), "clase": "bg-azul", "icono": "fa-solid fa-dollar-sign"},
                {"titulo": "Total egresos", "valor": sol(tj["e_"]), "clase": "bg-azul", "icono": "fa-solid fa-dollar-sign"}]
    filtros = (f'<input type="hidden" name="desde" value="{d_}"><input type="hidden" name="hasta" value="{h_}">'
               '<label>Tipo <select class="f" name="tipo"><option value="">Cualquiera</option>' +
               "".join(f'<option value="{v}" {"selected" if v == tipo else ""}>{t}</option>' for v, t in [("ingreso", "Ingresos"), ("egreso", "Egresos")]) +
               "</select></label>" +
               '<label>Operador <select class="f" name="operador"><option value="0">Cualquiera</option>' +
               "".join(f'<option value="{x["id"]}" {"selected" if int(x["id"]) == operador else ""}>{x["username"]}</option>'
                       for x in filas("SELECT id, CONCAT(username, IF(estado=1, '', ' (desactivado)')) username FROM login ORDER BY estado<>1, username")) + "</select></label>" +
               '<label>Router <select class="f" name="router"><option value="0">Cualquiera</option>' +
               "".join(f'<option value="{x["id"]}" {"selected" if int(x["id"]) == router else ""}>{x["nodo"]}</option>'
                       for x in filas("SELECT id, nodo FROM server ORDER BY id")) + "</select></label>")
    barra = ('<button type="button" class="btn" title="Filtros" onclick="document.getElementById(\'filtros-panel\').hidden^=1">'
             '<i class="fa-solid fa-filter"></i></button>' + _barra_rango(d_, h_))
    return _pagina(request, "lista.html", titulo="Ingresos & Egresos", pk="id", filas=lista, filtros=filtros, tarjetas=tarjetas,
                   barra=barra, filtros_ocultos=not (tipo or operador or router), modal_tam="md",
                   columnas=[("id", "ID", ""), ("referencia", "Referencia", "link"), ("fecha", "Fecha", "fecha"),
                             ("monto", "Monto", "soles"), ("tipo", "Tipo", "lbl"), ("proveedor", "Proveedor", ""),
                             ("operador", "Operador", ""), ("router", "Router", ""), ("descripcion", "Descripción", "")],
                   url_nuevo="/finanzas/ingresos-egresos/nuevo", url_editar="/finanzas/ingresos-egresos/{id}",
                   url_eliminar="/finanzas/ingresos-egresos/{id}/eliminar")


@r.get("/finanzas/ingresos-egresos/nuevo")
@r.get("/finanzas/ingresos-egresos/{gid:int}")
def gasto_form(request: Request, gid: int = 0):
    v = fila("SELECT * FROM gastos WHERE id=:i", i=gid) if gid else {"fecha": date.today().isoformat(), "tipo": "egreso"}
    if v and not isinstance(v.get("fecha"), str) and v.get("fecha"):
        v["fecha"] = v["fecha"].isoformat()
    return _pagina(request, "form.html", titulo="Editar Registro" if gid else "Nuevo Registro", grupos=_campos_gasto(), valores=v,
                   volver="/finanzas/ingresos-egresos", dos_col=True, ancho=["referencia"], boton="Guardar")


@r.post("/finanzas/ingresos-egresos/nuevo")
@r.post("/finanzas/ingresos-egresos/{gid:int}")
async def gasto_guardar(request: Request, gid: int = 0):
    try:
        form = await request.form()
        d = crud.valores_form([c for _, cs in _campos_gasto() for c in cs], form)
        up = form.get("adjunto")
        if up is not None and getattr(up, "filename", ""):
            import os as _os
            carpeta = "/archivos/gastos"
            _os.makedirs(carpeta, exist_ok=True)
            nombre = f"{datetime.now():%Y%m%d%H%M%S}-" + "".join(ch for ch in _os.path.basename(up.filename) if ch.isalnum() or ch in "._-")[:100]
            with open(_os.path.join(carpeta, nombre), "wb") as fh:
                fh.write(await up.read())
            d["archivo"] = nombre
        if not gid:
            d.update(idadmin=_op(request), moneda=1, estado=1)
            d = crud.completar("gastos", d)
        crud.guardar("gastos", "id", gid, d)
    except Exception as e:  # noqa: BLE001
        return _ir(f"/finanzas/ingresos-egresos/{gid or 'nuevo'}", error=str(e))
    return _ir("/finanzas/ingresos-egresos", ok="Movimiento guardado")


@r.post("/finanzas/ingresos-egresos/{gid:int}/eliminar")
def gasto_eliminar(gid: int):
    crud.eliminar("gastos", "id", gid)
    return _ir("/finanzas/ingresos-egresos", ok="Eliminado")


# ---------------------------------------------------------------- Reportes de pago (portal cliente)
@r.get("/finanzas/reportes-pago")
def reportes(request: Request, desde: str = "", hasta: str = ""):
    d, h = _rango_mes(desde, hasta)
    lista = filas("SELECT r.id, u.nombre cliente, r.asunto, r.total, r.fecha, r.transaccion, r.fecha2 enviado, r.estado, "
                  "r.tipo, r.lugar, r.nfactura, r.adjunto FROM reporte r LEFT JOIN usuarios u ON u.id=r.idcliente "
                  "WHERE DATE(r.fecha) BETWEEN :d AND :h ORDER BY r.id DESC LIMIT 3000", d=d, h=h)
    for x in lista:
        # 1 es el valor por defecto de la columna: el reporte recién enviado desde el portal
        x["estado"] = {1: "PENDIENTE", 0: "REVISADO", 2: "RECHAZADO"}.get(int(x["estado"] or 0), str(x["estado"]))
        x["adj"] = (f'<a href="/finanzas/reportes-pago/{x["id"]}/adjunto" target="_blank" title="Ver voucher"><i class="fa-solid fa-paperclip"></i></a>'
                    if x["adjunto"] else "")
    return _pagina(request, "lista.html", titulo="Reportes de pago", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("cliente", "Cliente", ""), ("asunto", "Asunto", ""), ("total", "Monto", "soles"),
                             ("fecha", "Fecha pago", "fecha"), ("transaccion", "# Operación", ""), ("enviado", "Enviado", ""),
                             ("tipo", "Tipo pago", ""), ("lugar", "Dscp. pago", ""), ("nfactura", "# Factura", ""),
                             ("estado", "Estado", "lbl"), ("adj", "", "html")],
                   barra=_barra_rango(d, h))


@r.get("/finanzas/reportes-pago/{rid:int}/adjunto")
def reporte_adjunto(rid: int):
    import os
    from fastapi.responses import FileResponse
    x = fila("SELECT adjunto FROM reporte WHERE id=:i", i=rid)
    ruta = f"/archivos/{(x or {}).get('adjunto') or ''}"
    if not x or not x["adjunto"] or ".." in x["adjunto"] or not os.path.isfile(ruta):
        return _ir("/finanzas/reportes-pago", error="El reporte no tiene adjunto")
    return FileResponse(ruta)


def _rango_mes(desde: str, hasta: str):
    """Rango de fechas como MikroWISP: por defecto el mes actual completo."""
    from datetime import date, timedelta
    hoy = date.today()
    ini = hoy.replace(day=1)
    return desde or ini.isoformat(), hasta or ((ini + timedelta(days=32)).replace(day=1) - timedelta(days=1)).isoformat()


def _barra_rango(d: str, h: str) -> str:
    """Rango de fechas dentro de la barra de la tabla (como MikroWISP); se aplica al cambiar."""
    return (f'<form class="grupo" onchange="this.submit()" style="margin:0"><input class="f" type="date" name="desde" value="{d}">'
            f'<span class="al">al</span><input class="f" type="date" name="hasta" value="{h}"></form>')


# ---------------------------------------------------------------- Pagos masivos (Excel con la plantilla de MikroWISP)
# Columnas de la plantilla: A dato a buscar · B ID factura (opcional: vacío = la factura impaga más antigua)
# · C comisión (opcional) · D fecha y hora (opcional, YYYY-mm-dd H:i:s) · E ID transacción (opcional).
BUSCAR_POR = [("cedula", "CEDULA,DNI,RUC,CUIT,NIT,SAT,RUT,RTN"), ("id", "ID Cliente"), ("pppuser", "Usuario PPP / Hotspot")]


@r.get("/finanzas/pagos-masivos")
def masivos(request: Request):
    return _pagina(request, "pagos_masivos.html", buscar_por=BUSCAR_POR, formas=pagos.FORMAS)


@r.get("/finanzas/pagos-masivos/plantilla")
def plantilla():
    from pathlib import Path
    datos = (Path(__file__).parent / "static" / "plantillas" / "Registrar-Pagos-Excel-Mikrowisp.xlsx").read_bytes()
    return Response(datos, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="Registrar-Pagos-Excel-InventaISP.xlsx"'})


def _cliente_por(tipo, dato):
    if tipo == "id":
        return fila("SELECT id, nombre FROM usuarios WHERE id=:b", b=int(dato) if str(dato).isdigit() else -1)
    if tipo == "pppuser":
        return fila("SELECT u.id, u.nombre FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.pppuser=:b LIMIT 1", b=dato)
    return fila("SELECT id, nombre FROM usuarios WHERE cedula=:b ORDER BY (estado='ACTIVO') DESC LIMIT 1", b=dato)


def _celda(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


@r.post("/finanzas/pagos-masivos")
async def masivos_revisar(request: Request, archivo: UploadFile | None = None):
    form = await request.form()
    tipo, forma = form.get("tipo", "cedula"), form.get("forma", "BCP")
    if form.get("confirmar") == "1":
        hechos, errores, activados = 0, [], 0
        for linea in (form.get("datos") or "").split("\n"):
            if not linea.strip():
                continue
            cid, fid, oper, fch, com = linea.split("|")
            try:
                pagos.registrar(int(cid), [int(fid)], forma, oper, datetime.fromisoformat(fch), _op(request), comision=Decimal(com or 0),
                                detalle="Pago masivo (Excel)")
                hechos += 1
                if pagos.activar_si_pagado(int(cid), _op(request), "pago masivo (Excel)"):
                    activados += 1
            except Exception as e:  # noqa: BLE001
                errores.append(f"factura {fid}: {e}")
        return _ir("/finanzas/pagos-masivos", ok=f"{hechos} pagos registrados" + (f", {activados} clientes reactivados" if activados else "") + (f"; {len(errores)} con error ({'; '.join(errores[:3])})" if errores else ""))
    nombre = (archivo.filename or "").lower() if archivo else ""
    if not nombre.endswith(".xlsx"):
        return _ir("/finanzas/pagos-masivos", error="El archivo debe ser la plantilla Excel (.xlsx)")
    import openpyxl
    try:
        hoja = openpyxl.load_workbook(io.BytesIO(await archivo.read()), read_only=True, data_only=True).active
        filas_x = list(hoja.iter_rows(min_row=2, max_col=5, values_only=True))
    except Exception:  # noqa: BLE001
        return _ir("/finanzas/pagos-masivos", error="No se pudo leer el Excel. Usa la plantilla sin cambiar el orden de las columnas.")
    filas_ok, revision, usadas = [], [], set()
    for i, row in enumerate(filas_x, 2):
        dato, fact, com, fch, trx = (_celda(c) for c in (list(row) + [None] * 5)[:5])
        if not dato:
            continue
        r_ = {"fila": i, "buscar": dato, "cliente": "", "factura": "", "monto": 0, "comision": com or "0", "fecha": "", "transaccion": trx}
        cl = _cliente_por(tipo, dato)
        if not cl:
            revision.append({**r_, "res": "Cliente no encontrado"})
            continue
        r_["cliente"] = cl["nombre"]
        if fact:
            f = fila("SELECT id, total, estado FROM facturas WHERE id=:f AND idcliente=:c", f=int(fact) if fact.isdigit() else -1, c=cl["id"])
            if not f or f["estado"] != "No pagado":
                revision.append({**r_, "factura": fact, "res": "Factura no encontrada o ya pagada"})
                continue
        else:
            f = fila("SELECT id, total FROM facturas WHERE idcliente=:c AND estado='No pagado' " +
                     ("AND id NOT IN :u " if usadas else "") + "ORDER BY vencimiento, id LIMIT 1", c=cl["id"],
                     **({"u": tuple(usadas)} if usadas else {}))
            if not f:
                revision.append({**r_, "res": "Sin facturas pendientes"})
                continue
        try:
            fecha = datetime.fromisoformat(fch) if fch else datetime.now()
            comi = Decimal(str(com or 0).replace(",", "."))
        except Exception:  # noqa: BLE001
            revision.append({**r_, "factura": int(f["id"]), "res": "Fecha o comisión inválida"})
            continue
        usadas.add(int(f["id"]))
        revision.append({**r_, "factura": int(f["id"]), "monto": f["total"], "comision": comi, "fecha": fecha.strftime("%d/%m/%Y %H:%M:%S"), "res": "Listo"})
        filas_ok.append(f"{int(cl['id'])}|{int(f['id'])}|{trx.replace('|', ' ')}|{fecha.isoformat()}|{comi}")
    for x in revision:
        x["res_color"] = "#00acac" if x["res"] == "Listo" else "#ff5b57"
    esc = __import__("html").escape
    pie = (f'<form method="post"><input type="hidden" name="confirmar" value="1"><input type="hidden" name="tipo" value="{esc(tipo)}">'
           f'<input type="hidden" name="forma" value="{esc(forma)}"><input type="hidden" name="datos" value="{esc(chr(10).join(filas_ok))}">'
           f'<p style="margin-top:14px"><button class="btn prim" {"disabled" if not filas_ok else ""}>Registrar {len(filas_ok)} pagos</button> '
           f'<a class="btn" href="/finanzas/pagos-masivos">Cancelar</a></p></form>')
    return _pagina(request, "lista.html", titulo="Validar archivo · Pagos masivos", pk="fila", filas=revision, pie=pie,
                   columnas=[("fila", "Fila", ""), ("buscar", "Dato a buscar", ""), ("cliente", "Cliente", ""), ("factura", "Factura", ""),
                             ("monto", "Monto", "soles"), ("comision", "Comisión", "soles"), ("fecha", "Fecha pago", ""),
                             ("transaccion", "ID transacción", ""), ("res", "Resultado", "lbl")])


# ---------------------------------------------------------------- acciones sobre facturas y pagos
@r.post("/facturas/{fid:int}/anular")
def anular(request: Request, fid: int):
    f = fila("SELECT estado, idcliente FROM facturas WHERE id=:i", i=fid)
    if not f or f["estado"] != "No pagado":
        return _ir(crud.volver_ref(request, f"/facturas/{fid}"), error="Solo se puede anular una factura sin pagar")
    with engine.begin() as c:
        c.execute(text("UPDATE facturas SET estado='anulado' WHERE id=:i"), {"i": fid})
    crud.log(int(f["idcliente"]), _op(request), f"Factura anulada - Nº: {fid}")
    return _ir(crud.volver_ref(request, f"/facturas/{fid}"), ok="Factura anulada")


@r.post("/facturas/{fid:int}/cobrar-anterior")
def cobrar_anterior(request: Request, fid: int):
    """Factura «ANTERIOR» (deuda de una ficha antigua que se unió, apartada de la deuda actual): vuelve a «No pagado», solo
    esa, para poder cobrarla, editarla o anularla. No registra ningún pago ni emite comprobante."""
    f = fila("SELECT idcliente, total FROM facturas WHERE id=:i", i=fid)
    with engine.begin() as c:
        n = c.execute(text("UPDATE facturas SET estado='No pagado' WHERE id=:i AND estado='anterior'"), {"i": fid}).rowcount if f else 0
    if not n:
        return _ir(crud.volver_ref(request, f"/facturas/{fid}"), error="Esta factura no está marcada como ANTERIOR")
    crud.log(int(f["idcliente"]), _op(request), f"Factura anterior vuelve a No pagado para cobrarla - Factura ID: {fid} (S/ {float(f['total'] or 0):.2f})")
    return _ir(crud.volver_ref(request, f"/facturas/{fid}"), ok=f"La factura Nº {fid} ya está en No pagado: ahora puedes cobrarla")


@r.post("/facturas/{fid:int}/eliminar")
def eliminar_factura(request: Request, fid: int):
    """Eliminar una factura sin pagos (como el botón Eliminar de MikroWISP)."""
    f = fila("SELECT estado, idcliente, total FROM facturas WHERE id=:i", i=fid)
    if not f:
        return _ir(crud.volver_ref(request, "/facturas"), error="Factura no encontrada")
    if valor("SELECT COUNT(*) FROM operaciones WHERE nfactura=:i", i=fid):
        return _ir(crud.volver_ref(request, "/facturas"), error="La factura tiene pagos: elimina primero el pago")
    with engine.begin() as c:
        c.execute(text("DELETE FROM facturaitems WHERE idfactura=:i"), {"i": fid})
        c.execute(text("DELETE FROM facturas WHERE id=:i"), {"i": fid})
        c.execute(text("UPDATE saldos SET iddestino=0, estado='no cobrado' WHERE iddestino=:i"), {"i": fid})
    crud.log(int(f["idcliente"]), _op(request), f"Factura eliminada - Nº: {fid} (S/ {float(f['total'] or 0):.2f}, estaba {f['estado']})")
    return _ir(crud.volver_ref(request, "/facturas"), ok=f"Factura Nº {fid} eliminada")


@r.post("/transacciones/{oid:int}/eliminar")
def eliminar_pago(request: Request, oid: int):
    o = fila("SELECT nfactura, idcliente, cobrado FROM operaciones WHERE id=:i", i=oid)
    if not o:
        return _ir("/transacciones", error="Pago no encontrado")
    with engine.begin() as c:
        c.execute(text("DELETE FROM operaciones WHERE id=:i"), {"i": oid})
        resto = c.execute(text("SELECT COUNT(*) FROM operaciones WHERE nfactura=:f"), {"f": o["nfactura"]}).scalar()
        if not resto:
            c.execute(text("UPDATE facturas SET estado='No pagado', pago='0000-00-00', cobrado=0, forma='' WHERE id=:f"),
                      {"f": o["nfactura"]})
    crud.log(int(o["idcliente"]), _op(request), f"Transacción eliminada (S/. {o['cobrado']}) - Factura: {int(o['nfactura'])}")
    return _ir(crud.volver_ref(request, f"/facturas/{int(o['nfactura'])}"), ok="Pago eliminado; la factura vuelve a estar sin pagar")


def _productos_factura():
    prods = filas("SELECT producto, descripcion, costo, impuesto, tipo FROM productos WHERE tipo IN ('producto','otro') ORDER BY tipo DESC, producto")
    return [(g, [p for p in prods if p["tipo"] == t]) for g, t in (("Productos", "producto"), ("Otros Productos y Servicios", "otro"))
            if any(p["tipo"] == t for p in prods)]


def _siguiente_venc(cid: int) -> date:
    dia = int(valor("SELECT diapago FROM tblavisouser WHERE cliente=:c", c=cid) or 1)
    hoy = date.today()
    sig = (hoy.replace(day=1) + timedelta(days=32)).replace(day=1)
    return sig.replace(day=min(dia, 28))


def _otros_pct(cid: int) -> Decimal:
    from . import phpser
    raw = valor("SELECT otros_impuestos FROM tblavisouser WHERE cliente=:c", c=cid) or ""
    try:
        d = phpser.loads(raw) if raw else {}
        return sum((Decimal(str(v or 0)) for v in (d or {}).values()), Decimal(0))
    except Exception:  # noqa: BLE001
        return Decimal(0)


@r.get("/facturas/nueva")
def factura_nueva(request: Request, cliente: int = 0, tipo: str = ""):
    c = fila("SELECT id, nombre FROM usuarios WHERE id=:i", i=cliente) if cliente else None
    servicios = tipo == "servicios"
    lineas = []
    if servicios and c:
        imp = 18
        lineas = [{"d": (x["descripcion"] or "").strip(), "p": f"{Decimal(x['costo'] or 0):.2f}", "i": f"{imp:.2f}", "c": 1}
                  for x in filas("SELECT descripcion, costo FROM tblservicios WHERE idcliente=:i ORDER BY id", i=cliente)]
    return _pagina(request, "factura_editor.html", titulo="Nueva Factura Servicio" if servicios else "Nueva Factura Libre",
                   cliente=c, fid=0, lineas=lineas, productos=_productos_factura(), completo=servicios, descuento=0,
                   otros_pct=float(_otros_pct(cliente)) if (servicios and c) else 0, boton="Crear Factura",
                   vencimiento=(_siguiente_venc(cliente) if (servicios and c) else date.today()).isoformat(), emitido=date.today().isoformat(),
                   accion="/facturas/nueva?tipo=servicios" + ("&modal=1" if request.query_params.get("modal") == "1" else "") if servicios else "")


def _lineas_form(form):
    out = []
    for d_, p_, i_, c_ in zip(form.getlist("descripcion"), form.getlist("precio"), form.getlist("imp"), form.getlist("cant")):
        precio = Decimal(p_ or "0")
        if not (d_ or "").strip() and not precio:
            continue
        out.append(((d_ or "").strip(), precio, Decimal(i_ or "0"), max(int(Decimal(c_ or "1")), 1)))
    if not out:
        raise ValueError("Agrega al menos una línea")
    return out


def _totales(lineas, otros_pct=Decimal(0)):
    total = sum((p * c for _, p, _, c in lineas), Decimal(0))
    sub = sum(((p * c) / (1 + i / 100) for _, p, i, c in lineas), Decimal(0)).quantize(Decimal("0.01"))
    otros = (total * otros_pct / 100).quantize(Decimal("0.01"))
    return total + otros, sub, total - sub


@r.post("/facturas/nueva")
async def factura_nueva_guardar(request: Request):
    form = await request.form()
    de_servicios = request.query_params.get("tipo") == "servicios"
    cid = int(form.get("cliente") or 0)
    try:
        if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
            raise ValueError("Cliente no encontrado")
        lineas = _lineas_form(form)
        total, sub, igv = _totales(lineas, _otros_pct(cid) if de_servicios else Decimal(0))
        with engine.begin() as c:
            fid = c.execute(text(
                "INSERT INTO facturas (legal, idcliente, emitido, vencimiento, pago, total, forma, estado, tipo, cobrado, "
                "iva_igv, sub_total, impuesto, saldo, moneda) VALUES (0, :c, :e, :v, '0000-00-00', :t, '', 'No pagado', :tp, 0, "
                ":igv, :sub, 'NO', 0, 1)"), {"c": cid, "e": form.get("emitido") or date.today(), "v": form.get("vencimiento"),
                                              "t": total, "igv": igv, "sub": sub, "tp": 2 if de_servicios else 1}).lastrowid
            for d_, p_, i_, c_ in lineas:
                c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, "
                               "impuesto911, clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :m, 0, :u, :i, 0, 0, '', 0, 0)"),
                          {"f": fid, "d": d_, "m": p_, "u": c_, "i": i_})
        crud.log(cid, _op(request), f"Nueva factura {'de servicios' if de_servicios else 'libre'} creada - Nº: {fid}")
    except Exception as e:  # noqa: BLE001
        return _ir(f"/facturas/nueva?cliente={cid}" + ("&tipo=servicios" if de_servicios else ""), error=str(e))
    return _ir(f"/clientes/{cid}?tab=facturacion", ok=f"Factura Nº {fid} creada")


# ---------------------------------------------------------------- Editar factura y editar pago
@r.get("/facturas/{fid:int}/editar")
def factura_editar(request: Request, fid: int):
    f = fila("SELECT id, estado, emitido, vencimiento, idcliente FROM facturas WHERE id=:i", i=fid)
    if not f:
        return _ir("/facturas", error="Factura no encontrada")
    items = filas("SELECT descripcion, cantidad, impuesto, unidades FROM facturaitems WHERE idfactura=:i ORDER BY id", i=fid)
    lineas = [{"d": i["descripcion"] or "", "p": f"{Decimal(i['cantidad'] or 0):.2f}", "i": f"{Decimal(i['impuesto'] or 0):.2f}",
               "c": int(i["unidades"] or 1)} for i in items]
    return _pagina(request, "factura_editor.html", titulo="Editar Factura", cliente=None, fid=fid, lineas=lineas,
                   productos=_productos_factura(), completo=True, descuento=0, otros_pct=0, boton="Guardar cambios",
                   vencimiento=str(f["vencimiento"]), emitido=str(f["emitido"]), accion="",
                   aviso="" if f["estado"] == "No pagado" else "Solo se pueden editar facturas sin pagar.")


@r.post("/facturas/{fid:int}/editar")
async def factura_editar_guardar(request: Request, fid: int):
    form = await request.form()
    f = fila("SELECT estado, idcliente FROM facturas WHERE id=:i", i=fid)
    if not f or f["estado"] != "No pagado":
        return _ir(f"/facturas/{fid}", error="Solo se pueden editar facturas sin pagar")
    try:
        lineas = _lineas_form(form)
    except ValueError as e:
        return _ir(f"/facturas/{fid}/editar", error=str(e))
    total, sub, igv = _totales(lineas)
    with engine.begin() as c:
        c.execute(text("DELETE FROM facturaitems WHERE idfactura=:i"), {"i": fid})
        for d_, p_, i_, u_ in lineas:
            c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, "
                           "impuesto911, clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :c, 0, :u, :i, 0, 0, '', 0, 0)"),
                      {"f": fid, "d": d_, "c": p_, "u": u_, "i": i_})
        c.execute(text("UPDATE facturas SET emitido=:e, vencimiento=:v, total=:t, sub_total=:s, iva_igv=:g WHERE id=:i"),
                  {"e": form.get("emitido"), "v": form.get("vencimiento"), "t": total, "s": sub, "g": igv, "i": fid})
    crud.log(int(f["idcliente"]), _op(request), f"Factura Editada - Nº: {fid}")
    return _ir(f"/facturas/{fid}", ok="Factura actualizada")


@r.get("/transacciones/{oid:int}/editar")
def pago_editar(request: Request, oid: int):
    o = fila("SELECT * FROM operaciones WHERE id=:i", i=oid)
    if not o:
        return _ir("/transacciones", error="Pago no encontrado")
    fs = pagos.formas()
    grupos = [("", [Campo("forma_pago", "Forma de pago", "select", [(x["nombre"], x["nombre"]) for x in fs], requerido=True),
                               Campo("descripcion_pago", "Detalle forma pago", "select", [("", "")] + [(d, d) for x in fs for d in x["detalles"]]),
                               Campo("fecha_pago", "Fecha & Hora"), Campo("transaccion", "Nº transacción"),
                               Campo("cobrado", "Monto", "numero", requerido=True, prefijo="S/."), Campo("comision", "Comisión", "numero", prefijo="S/."),
                               Campo("descripcion", "Notas", "area")])]
    return _pagina(request, "form.html", titulo="Editar Transacción", grupos=grupos, valores=o, volver=f"/facturas/{int(o['nfactura'])}",
                   apilado=True, sin_cerrar=True, boton_borde=True, boton="Guardar cambios", nota_plana=True,
                   nota=f'<h5 style="font-size:14px;margin:0 0 4px;font-weight:600">Pago de la factura Nº {int(o["nfactura"]):08d}</h5>')


@r.post("/transacciones/{oid:int}/editar")
async def pago_editar_guardar(request: Request, oid: int):
    form = await request.form()
    o = fila("SELECT nfactura, idcliente FROM operaciones WHERE id=:i", i=oid)
    campos = ["forma_pago", "descripcion_pago", "fecha_pago", "transaccion", "cobrado", "comision", "descripcion"]
    d = {k: (form.get(k) or "").strip() for k in campos}
    with engine.begin() as c:
        c.execute(text("UPDATE operaciones SET " + ", ".join(f"{k}=:{k}" for k in campos) + " WHERE id=:i"), {**d, "i": oid})
        c.execute(text("UPDATE facturas SET forma=:f WHERE id=:n"), {"f": d["forma_pago"], "n": o["nfactura"]})
    crud.log(int(o["idcliente"]), _op(request), f"Editar Transacción - Factura: {int(o['nfactura'])}")
    return _ir(f"/facturas/{int(o['nfactura'])}", ok="Pago actualizado")
