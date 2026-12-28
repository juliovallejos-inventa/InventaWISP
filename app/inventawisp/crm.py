"""ERP (antes CRM) dentro de InventaWISP: KPI clientes, Reportes de ventas y Personal.

Reemplaza al backoffice PHP (crm.inventa.red). Los KPI y los reportes se calculan en vivo sobre la base de Inventa ISP
(tblservicios.instalado, usuarios.Vendedor = DNI del vendedor). Personal es la lista de RRHH: tabla propia identificada
por DNI, SIN relación con los operadores del sistema (se separará como RRHH: sueldos, descuentos, etc.).
Permisos: Ajustes › Gestión de personal › ERP (llaves crm/*, se conservan para no perder los permisos ya dados).
"""
import csv
import io
import os
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import text

from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()
BASE = "/erp"
ARCHIVOS = "/archivos/erp"
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
DIAS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
MODALIDADES = ["Planilla", "Contrato", "Temporal", "Externo"]
# bancos y cajas del Perú para la cuenta de pago («Otro» permite escribir el nombre)
BANCOS = ["BCP", "BBVA", "Interbank", "Scotiabank", "Banco de la Nación", "BanBif", "Banco Pichincha", "Mibanco", "Banco GNB", "Banco Falabella",
          "Banco Ripley", "Banco de Comercio", "Santander", "Caja Piura", "Caja Trujillo", "Caja Sullana", "Caja Arequipa", "Caja Huancayo", "Caja Cusco",
          "Caja Tacna", "Caja Ica", "Caja Paita", "Caja Maynas"]
VEND = "COALESCE(NULLIF(TRIM(u.Vendedor),''),'SIN VENDEDOR')"
NODO = "COALESCE(NULLIF(TRIM(sr.nodo),''),'SIN NODO')"
_LISTO = False


def tablas():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_crm_personal_tipos (id INT AUTO_INCREMENT PRIMARY KEY, slug VARCHAR(40) NOT NULL, nombre VARCHAR(80) NOT NULL, "
                       "activo TINYINT NOT NULL DEFAULT 1, creado DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY u (slug))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_crm_personal (id INT AUTO_INCREMENT PRIMARY KEY, dni VARCHAR(30) NOT NULL, nombre VARCHAR(180) NOT NULL, "
                       "fecha_nacimiento DATE NULL, celular VARCHAR(40) NOT NULL DEFAULT '', correo VARCHAR(180) NOT NULL DEFAULT '', telefono VARCHAR(40) NOT NULL DEFAULT '', "
                       "direccion VARCHAR(255) NOT NULL DEFAULT '', brevete_archivo VARCHAR(255) NOT NULL DEFAULT '', tipo_id INT NOT NULL, modalidad VARCHAR(20) NULL, "
                       "fecha_ingreso DATE NULL, fecha_salida DATE NULL, talla_polo VARCHAR(20) NOT NULL DEFAULT '', talla_camisa VARCHAR(20) NOT NULL DEFAULT '', "
                       "talla_pantalon VARCHAR(20) NOT NULL DEFAULT '', talla_zapatos VARCHAR(20) NOT NULL DEFAULT '', activo TINYINT NOT NULL DEFAULT 1, "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP, actualizado DATETIME NULL, UNIQUE KEY u_dni (dni), KEY t (tipo_id), KEY n (nombre))"))
        # licencia de conducir: los datos del chofer viven aquí; Carros solo los muestra
        for col in ("es_chofer TINYINT NOT NULL DEFAULT 0", "brevete_numero VARCHAR(40) NOT NULL DEFAULT ''", "brevete_clase VARCHAR(20) NOT NULL DEFAULT ''",
                    "brevete_emision DATE NULL", "brevete_vence DATE NULL", "brevete_notas TEXT NULL",
                    # interno = registro de uso interno (p. ej. el chofer genérico de Carros): no se ve en Personal
                    "interno TINYINT NOT NULL DEFAULT 0",
                    # cuenta de pago
                    "banco VARCHAR(60) NOT NULL DEFAULT ''", "cuenta_tipo VARCHAR(20) NOT NULL DEFAULT ''", "cuenta_numero VARCHAR(30) NOT NULL DEFAULT ''",
                    "cci VARCHAR(20) NOT NULL DEFAULT ''", "cuenta_titular VARCHAR(180) NOT NULL DEFAULT ''",
                    # remuneración (ERP › Pagos al personal)
                    "area VARCHAR(30) NOT NULL DEFAULT ''", "bruto DECIMAL(10,2) NOT NULL DEFAULT 0", "descuentos_ley TINYINT NOT NULL DEFAULT 1",
                    "afp_pct DECIMAL(5,2) NOT NULL DEFAULT 13.50", "essalud_pct DECIMAL(5,2) NOT NULL DEFAULT 9.00",
                    "combo DECIMAL(10,2) NOT NULL DEFAULT 0", "quincena DECIMAL(10,2) NOT NULL DEFAULT 0",
                    # RRHH: rol en ventas / técnica, a quién reporta, equipo o cuadrilla, jornada y turno (rrhh.py)
                    "rol VARCHAR(20) NOT NULL DEFAULT ''", "jefe_id INT NULL", "grupo_id INT NULL", "jornada VARCHAR(10) NOT NULL DEFAULT ''",
                    "turno VARCHAR(10) NOT NULL DEFAULT ''", "horario_estudios VARCHAR(255) NOT NULL DEFAULT ''",
                    # usuario del sistema (login) de la persona: con él ve sus propias ventas en ERP › Vendedor / Supervisor
                    "operador_id INT NULL",
                    # quién la registró (login): un supervisor o jefe ve las fichas que creó y las de su rama
                    "creado_por INT NULL",
                    # Julio 17/12: celular de la empresa asignado a la persona (con historial en iw_crm_personal_cel_log)
                    "celular_asignado VARCHAR(80) NOT NULL DEFAULT ''",
                    "cel_equipo TINYINT NOT NULL DEFAULT 0", "cel_equipo_obs TEXT NULL", "ruc_empresa VARCHAR(11) NULL"):
            c.execute(text(f"ALTER TABLE iw_crm_personal ADD COLUMN IF NOT EXISTS {col}"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_crm_personal_cel_log (id INT AUTO_INCREMENT PRIMARY KEY, personal_id INT NOT NULL, "
                       "antes VARCHAR(255) NOT NULL DEFAULT '', despues VARCHAR(255) NOT NULL DEFAULT '', operador INT NOT NULL DEFAULT 0, "
                       "fecha DATETIME DEFAULT CURRENT_TIMESTAMP, KEY p (personal_id))"))
        if not c.execute(text("SELECT COUNT(*) FROM iw_crm_personal_tipos")).scalar():
            for s, n in (("administrativo", "Administrativo"), ("ventas", "Ventas"), ("tecnico", "Técnico"), ("externo", "Externo"), ("almacen", "Almacén"), ("otro", "Otro")):
                c.execute(text("INSERT INTO iw_crm_personal_tipos (slug, nombre) VALUES (:s, :n)"), {"s": s, "n": n})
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


def _puede(request, permiso: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, "crm/" + permiso)


def ROLES_TXT() -> dict:  # noqa: N802
    from . import rrhh
    return rrhh.ROLES


def _csv(nombre: str, filas_: list[list]) -> Response:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    for f in filas_:
        w.writerow(f)
    return Response("﻿" + out.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


def _personal_por_dni() -> dict:
    tablas()
    return {(x["dni"] or "").strip(): x for x in filas("SELECT p.dni, p.nombre, t.nombre tipo FROM iw_crm_personal p LEFT JOIN iw_crm_personal_tipos t ON t.id=p.tipo_id WHERE p.interno=0")}


def _nombre_vendedor(dni: str, pers: dict) -> tuple[str, str]:
    """(nombre, tipo de personal) del vendedor según su DNI, igual que el sistema anterior."""
    if dni == "SIN VENDEDOR":
        return "Sin vendedor asignado", "Sin vendedor"
    p = pers.get(dni)
    return (p["nombre"], p["tipo"] or "Sin tipo de personal") if p else ("No encontrado en Personal", "Sin tipo de personal")


def _semanas(anio: int, mes: int) -> list[dict]:
    """Semanas de lunes a domingo recortadas dentro del mes (la Semana 1 empieza el día 1)."""
    ini = date(anio, mes, 1)
    fin = (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    out, cur, n = [], ini, 1
    while cur <= fin:
        f = min(cur + timedelta(days=6 - cur.weekday()), fin)
        out.append({"n": n, "ini": cur, "fin": f, "label": f"Semana {n} · {cur:%d/%m} al {f:%d/%m}",
                    "rango": f"Del día {cur.day} ({DIAS[cur.weekday()]}) al {f.day} ({DIAS[f.weekday()]})"})
        cur, n = f + timedelta(days=1), n + 1
    return out


# ================================================================ REPORTES DE VENTAS
def _dnis_alcance_ventas(request):
    """Julio 18/12: el supervisor (y el jefe de ventas) ve en Reportes de ventas solo a su equipo; None = todos."""
    from . import acceso, ventas_campo as vc
    op = request.state.op or {}
    if acceso.es_libre(op) or int(op.get("id") or 0) == 1:
        return None
    me = vc.yo(request)
    perfil = valor("SELECT perfil FROM iw_erp_acceso WHERE login_id=:i", i=int(op.get("id") or 0)) or ""
    rol = (me or {}).get("rol") or perfil
    if rol not in ("supervisor", "jefe_ventas"):
        return None
    ids = vc.equipo_de(int(me["id"])) if me else []
    if not ids:
        return set()
    return {(x["dni"] or "").strip() for x in filas(f"SELECT dni FROM iw_crm_personal WHERE id IN ({','.join(map(str, ids))})") if (x["dni"] or "").strip()}


def _datos_ventas(anio: int, mes: int, semana: int, tipos: list[str], dnis=None):
    sems = _semanas(anio, mes)
    sel = next((s for s in sems if s["n"] == semana), None)
    d_ = sel["ini"] if sel else date(anio, mes, 1)
    h_ = sel["fin"] if sel else sems[-1]["fin"]
    rows = filas(f"SELECT {VEND} vendedor_dni, u.id cliente_id, u.cedula cliente_dni, u.nombre cliente_nombre, p.plan cliente_plan, s.instalado fecha_venta, "
                 f"COALESCE(s.costo,0) costo, {NODO} nodo FROM tblservicios s LEFT JOIN usuarios u ON u.id=s.idcliente LEFT JOIN perfiles p ON p.id=s.idperfil "
                 f"LEFT JOIN server sr ON sr.id=s.nodo WHERE DATE(s.instalado) BETWEEN :d AND :h ORDER BY {VEND}, s.instalado DESC, u.nombre", d=d_, h=h_)
    pers = _personal_por_dni()
    from . import vendedores as _vd
    m_ = _vd.mapa()
    res = {}
    for x in rows:
        dni = _vd.resolver(x["vendedor_dni"], m_)
        if dnis is not None and (dni or "").strip() not in dnis:
            continue
        nom, tipo = _nombre_vendedor(dni, pers)
        v = res.setdefault(dni, {"dni": dni, "nombre": nom, "tipo": tipo, "ventas": 0, "monto": 0.0, "clientes": []})
        v["ventas"] += 1
        v["monto"] += float(x["costo"] or 0)
        v["clientes"].append(x)
    todos_tipos = sorted({v["tipo"] for v in res.values()}, key=str.lower)
    vend = [v for v in res.values() if not tipos or v["tipo"] in tipos]
    vend.sort(key=lambda v: (-v["ventas"], -v["monto"]))
    planes, nodos = defaultdict(lambda: [0, 0.0]), defaultdict(lambda: [0, 0.0])
    for v in vend:
        for x in v["clientes"]:
            for dic, k in ((planes, (x["cliente_plan"] or "").strip() or "Sin plan"), (nodos, x["nodo"])):
                dic[k][0] += 1
                dic[k][1] += float(x["costo"] or 0)
    orden = lambda d: sorted(([k, n, m] for k, (n, m) in d.items()), key=lambda t: (-t[1], -t[2]))  # noqa: E731
    tv, tm = sum(v["ventas"] for v in vend), sum(v["monto"] for v in vend)
    faltan = [v for v in vend if v["nombre"] == "No encontrado en Personal"]
    return {"sems": sems, "sel": sel, "d": d_, "h": h_, "vend": vend, "tipos": todos_tipos, "tv": tv, "tm": tm, "ticket": tm / tv if tv else 0,
            "planes": orden(planes), "nodos": orden(nodos), "faltan": faltan}


def _param_ventas(request, anio, mes, semana):
    hoy = date.today()
    anio = anio if 2000 <= anio <= 2100 else hoy.year
    mes = mes if 1 <= mes <= 12 else hoy.month
    return anio, mes, semana, [t for t in request.query_params.getlist("tipo") if t.strip()]


@r.get(BASE + "/ventas")
def ventas(request: Request, anio: int = 0, mes: int = 0, semana: int = 0):
    anio, mes, semana, tipos = _param_ventas(request, anio, mes, semana)
    k = _datos_ventas(anio, mes, semana, tipos, _dnis_alcance_ventas(request))
    anios = [int(x["y"]) for x in filas("SELECT DISTINCT YEAR(instalado) y FROM tblservicios WHERE instalado IS NOT NULL AND instalado<>'0000-00-00' ORDER BY y DESC")] or [anio]
    qs = urlencode([("anio", anio), ("mes", mes), ("semana", semana)] + [("tipo", t) for t in tipos])
    return _pagina(request, "crm_ventas.html", k=k, anio=anio, mes=mes, semana=semana, tipos_sel=tipos, anios=anios, meses=MESES,
                   exportar=_puede(request, "ventas/exportar"), csv=f"{BASE}/ventas.csv?{qs}", titulo_periodo=f"{MESES[mes]} {anio}")


@r.get(BASE + "/ventas.csv")
def ventas_csv(request: Request, anio: int = 0, mes: int = 0, semana: int = 0):
    anio, mes, semana, tipos = _param_ventas(request, anio, mes, semana)
    k = _datos_ventas(anio, mes, semana, tipos, _dnis_alcance_ventas(request))
    out = [["Reporte de ventas", f"{k['d']:%d/%m/%Y} al {k['h']:%d/%m/%Y}"], ["Ventas", k["tv"]], ["Monto total", f"{k['tm']:.2f}"], [],
           ["DNI vendedor", "Nombre vendedor", "Tipo de personal", "DNI cliente", "Cliente", "Plan", "Router", "Fecha de venta", "Monto"]]
    for v in k["vend"]:
        for x in v["clientes"]:
            out.append([v["dni"], v["nombre"], v["tipo"], x["cliente_dni"] or "", x["cliente_nombre"] or "", x["cliente_plan"] or "", x["nodo"],
                        f"{x['fecha_venta']:%d/%m/%Y}" if x["fecha_venta"] else "", f"{float(x['costo'] or 0):.2f}"])
    return _csv(f"ventas_{k['d']}_{k['h']}.csv", out)


# ================================================================ KPI CLIENTES
E_ACT = "UPPER(COALESCE(u.estado,'')) LIKE '%ACTIVO%'"
E_SUS = "UPPER(COALESCE(u.estado,'')) LIKE '%SUSP%'"
E_BAJ = "(UPPER(COALESCE(u.estado,'')) LIKE '%BAJA%' OR UPPER(COALESCE(u.estado,'')) LIKE '%RETIR%' OR UPPER(COALESCE(u.estado,'')) LIKE '%CORT%')"


def _linea(rows, claves, w=920, h=300, px=52, pt=34, pb=46):
    """Puntos SVG de un gráfico de líneas (misma escala para todas las series de `claves`)."""
    n = len(rows)
    mx = max([float(x.get(k) or 0) for x in rows for k in claves] or [1]) or 1
    iw, ih = w - 2 * px, h - pt - pb
    series = {}
    for k in claves:
        pts = []
        for i, x in enumerate(rows):
            v = float(x.get(k) or 0)
            pts.append((round(px + (iw / 2 if n == 1 else iw / (n - 1) * i), 1), round(pt + ih - v / mx * ih, 1), v))
        series[k] = pts
    return {"series": series, "max": mx, "w": w, "h": h, "px": px, "pt": pt, "pb": pb,
            "x": [round(px + (iw / 2 if n == 1 else iw / (n - 1) * i), 1) for i in range(n)]}


def _datos_kpi(anio, mes: int, tope: date | None = None):
    """Todo lo de KPI clientes en el periodo. `tope` corta cada mes (o cada año) en el mismo día que esa fecha, para comparar
    un periodo en curso con uno completo: con tope 26/12, un mes va del 1 al 26 y un año, del 1 de enero al 26 de diciembre."""
    cond, p = ["s.instalado IS NOT NULL", "s.instalado <> '0000-00-00'"], {}
    hasta = lambda col: f"DAY({col})<=:t" if 1 <= mes <= 12 else f"MONTH({col})*100+DAY({col})<=:t"  # noqa: E731
    if tope:
        p["t"] = tope.day if 1 <= mes <= 12 else tope.month * 100 + tope.day
        cond.append(hasta("s.instalado"))
    if anio != "all":
        cond.append("YEAR(s.instalado)=:a"); p["a"] = int(anio)
    if 1 <= mes <= 12:
        cond.append("MONTH(s.instalado)=:m"); p["m"] = mes
    w = " AND ".join(cond)
    base = f"FROM tblservicios s LEFT JOIN usuarios u ON u.id=s.idcliente WHERE {w}"
    tar = fila(f"SELECT COUNT(DISTINCT u.id) clientes, COUNT(s.id) servicios, SUM(CASE WHEN {E_ACT} THEN 1 ELSE 0 END) activos, "
               f"SUM(CASE WHEN {E_SUS} THEN 1 ELSE 0 END) suspendidos, SUM(CASE WHEN {E_BAJ} THEN 1 ELSE 0 END) bajas, SUM(COALESCE(s.costo,0)) monto {base}", **p) or {}
    mensual = filas(f"SELECT YEAR(s.instalado) anio, MONTH(s.instalado) mes, COUNT(s.id) instalados, SUM(CASE WHEN {E_SUS} THEN 1 ELSE 0 END) suspendidos, "
                    f"SUM(CASE WHEN {E_BAJ} THEN 1 ELSE 0 END) dados_baja, SUM(COALESCE(s.costo,0)) costo_mensual {base} "
                    f"GROUP BY YEAR(s.instalado), MONTH(s.instalado) ORDER BY anio, mes", **p)
    # retiros reales por mes (fecha de retiro del cliente): MikroWISP borra los servicios del retirado, así que no salen por servicio
    cr, pr = ["u.estado='RETIRADO'", "a.fecha_retirado IS NOT NULL", "a.fecha_retirado <> '0000-00-00'"], {}
    if anio != "all":
        cr.append("YEAR(a.fecha_retirado)=:a"); pr["a"] = int(anio)
    if 1 <= mes <= 12:
        cr.append("MONTH(a.fecha_retirado)=:m"); pr["m"] = mes
    if tope:
        cr.append(hasta("a.fecha_retirado")); pr["t"] = p["t"]
    ret = {(int(x["anio"]), int(x["mes"])): int(x["n"]) for x in filas(
        f"SELECT YEAR(a.fecha_retirado) anio, MONTH(a.fecha_retirado) mes, COUNT(*) n FROM usuarios u JOIN tblavisouser a ON a.cliente=u.id "
        f"WHERE {' AND '.join(cr)} GROUP BY anio, mes", **pr)}
    for x in mensual:
        x["label"] = f"{MESES[int(x['mes'])]} {x['anio']}"
        x["retirados"] = ret.get((int(x["anio"]), int(x["mes"])), 0)
        x["neto"] = int(x["instalados"]) - x["retirados"]
    tot_mes = {(int(x["anio"]), int(x["mes"])): float(x["costo_mensual"] or 0) for x in mensual}
    sem = filas(f"SELECT anio, mes, inicio_semana, fin_semana, COUNT(id) ventas, SUM(costo) venta_semana FROM (SELECT s.id, COALESCE(s.costo,0) costo, "
                f"YEAR(s.instalado) anio, MONTH(s.instalado) mes, CASE WHEN DATE_SUB(DATE(s.instalado), INTERVAL WEEKDAY(s.instalado) DAY) < DATE_FORMAT(s.instalado,'%Y-%m-01') "
                f"THEN DATE_FORMAT(s.instalado,'%Y-%m-01') ELSE DATE_SUB(DATE(s.instalado), INTERVAL WEEKDAY(s.instalado) DAY) END inicio_semana, "
                f"CASE WHEN DATE_ADD(DATE_SUB(DATE(s.instalado), INTERVAL WEEKDAY(s.instalado) DAY), INTERVAL 6 DAY) > LAST_DAY(s.instalado) THEN LAST_DAY(s.instalado) "
                f"ELSE DATE_ADD(DATE_SUB(DATE(s.instalado), INTERVAL WEEKDAY(s.instalado) DAY), INTERVAL 6 DAY) END fin_semana {base}) w "
                f"GROUP BY anio, mes, inicio_semana, fin_semana ORDER BY anio DESC, mes DESC, inicio_semana", **p)
    semanal = {}
    for x in sem:
        k = (int(x["anio"]), int(x["mes"]))
        g = semanal.setdefault(k, {"titulo": f"{MESES[k[1]]} {k[0]}", "total": tot_mes.get(k, 0), "semanas": []})
        ini = x["inicio_semana"] if isinstance(x["inicio_semana"], date) else date.fromisoformat(str(x["inicio_semana"])[:10])
        fin = x["fin_semana"] if isinstance(x["fin_semana"], date) else date.fromisoformat(str(x["fin_semana"])[:10])
        pct = float(x["venta_semana"] or 0) / g["total"] * 100 if g["total"] else 0
        g["semanas"].append({"n": len(g["semanas"]) + 1, "rango": f"Del día {ini.day} ({DIAS[ini.weekday()]}) al {fin.day} ({DIAS[fin.weekday()]})",
                             "ventas": int(x["ventas"]), "monto": float(x["venta_semana"] or 0), "pct": pct})
    for g in semanal.values():
        mejor = max(g["semanas"], key=lambda s: s["monto"]) if g["semanas"] else None
        for s in g["semanas"]:
            s["tono"] = ("Mejor semana", "#2e7d32") if s is mejor else ("Semana fuerte", "#348fe2") if s["pct"] >= 35 else \
                ("Semana media", "#f59c1a") if s["pct"] >= 20 else ("Semana baja", "#ff5b57")
    estados = filas(f"SELECT COALESCE(u.estado,'SIN ESTADO') estado, COUNT(DISTINCT u.id) total FROM usuarios u LEFT JOIN tblservicios s ON s.idcliente=u.id "
                    f"WHERE {w} GROUP BY COALESCE(u.estado,'SIN ESTADO') ORDER BY total DESC LIMIT 20", **p)
    planes = filas(f"SELECT COALESCE(pf.plan, CONCAT('Perfil ',s.idperfil)) plan, COALESCE(pf.costo,0) precio, COUNT(s.id) total, SUM(COALESCE(s.costo,0)) monto "
                   f"FROM tblservicios s LEFT JOIN perfiles pf ON pf.id=s.idperfil LEFT JOIN usuarios u ON u.id=s.idcliente WHERE {w} "
                   f"GROUP BY COALESCE(pf.plan, CONCAT('Perfil ',s.idperfil)), COALESCE(pf.costo,0) ORDER BY total DESC", **p)
    # el vendedor escrito a mano («tatiana asenjo») se suma a su DNI según ERP › Equivalencias de vendedor
    from . import vendedores as _vd
    m_ = _vd.mapa()
    det, acum = defaultdict(list), {}
    for x in filas(f"SELECT {VEND} vendedor, u.id cliente_id, u.cedula cliente_dni, u.nombre cliente_nombre, pf.plan cliente_plan, s.instalado, s.costo "
                   f"FROM tblservicios s LEFT JOIN usuarios u ON u.id=s.idcliente LEFT JOIN perfiles pf ON pf.id=s.idperfil WHERE {w} "
                   f"ORDER BY s.instalado DESC, u.nombre", **p):
        k_ = _vd.resolver(x["vendedor"], m_)
        x["vendedor"] = k_
        det[k_].append(x)
        a_ = acum.setdefault(k_, {"vendedor": k_, "cl": set(), "servicios": 0, "monto": 0.0})
        a_["cl"].add(x["cliente_id"]); a_["servicios"] += 1; a_["monto"] += float(x["costo"] or 0)
    vend_todos = sorted(({"vendedor": a_["vendedor"], "clientes": len(a_["cl"]), "servicios": a_["servicios"], "monto": a_["monto"]} for a_ in acum.values()),
                        key=lambda v: -v["servicios"])
    pers = _personal_por_dni()
    # ventas por supervisor / jefe: las suyas más las de toda su rama (jefe_id)
    gente = filas("SELECT id, dni, nombre, rol, jefe_id FROM iw_crm_personal")
    hijos = defaultdict(list)
    for g_ in gente:
        if g_["jefe_id"]:
            hijos[int(g_["jefe_id"])].append(g_)
    equipos = []
    for g_ in gente:
        if (g_["rol"] or "") not in ("supervisor", "jefe_ventas") and not hijos.get(int(g_["id"])):
            continue
        rama, pila, vistos = [], [g_], set()
        while pila:
            y = pila.pop()
            if y["id"] in vistos:
                continue
            vistos.add(y["id"]); rama.append(y); pila.extend(hijos.get(int(y["id"]), []))
        miembros = []
        for y in rama:
            a_ = acum.get((y["dni"] or "").strip())
            if a_:
                miembros.append({"nombre": y["nombre"], "dni": y["dni"], "propio": y["id"] == g_["id"], "servicios": a_["servicios"], "monto": a_["monto"]})
        if not miembros and (g_["rol"] or "") not in ("supervisor", "jefe_ventas"):
            continue
        miembros.sort(key=lambda m: -m["servicios"])
        equipos.append({"id": int(g_["id"]), "nombre": g_["nombre"], "rol": (g_["rol"] or "").replace("_", " "), "personas": len(rama) - 1, "miembros": miembros,
                        "propias": sum(m["servicios"] for m in miembros if m["propio"]),
                        "servicios": sum(m["servicios"] for m in miembros), "monto": sum(m["monto"] for m in miembros)})
    equipos.sort(key=lambda e: -e["servicios"])
    for v in vend_todos:
        v["nombre"] = _nombre_vendedor(v["vendedor"], pers)[0]
    vend = vend_todos[:15]
    for v in vend:
        v["detalle"] = det.get(v["vendedor"], [])
    routers = filas(f"SELECT {NODO} nodo, COUNT(s.id) servicios, SUM(CASE WHEN {E_ACT} THEN 1 ELSE 0 END) activos, SUM(COALESCE(s.costo,0)) monto "
                    f"FROM tblservicios s LEFT JOIN usuarios u ON u.id=s.idcliente LEFT JOIN server sr ON sr.id=s.nodo WHERE {w} GROUP BY {NODO} ORDER BY servicios DESC", **p)
    rm = filas(f"SELECT {NODO} nodo, YEAR(s.instalado) anio, MONTH(s.instalado) mes, COUNT(s.id) n FROM tblservicios s LEFT JOIN server sr ON sr.id=s.nodo "
               f"WHERE {w} GROUP BY {NODO}, YEAR(s.instalado), MONTH(s.instalado) ORDER BY anio, mes", **p)
    r_meses = sorted({(int(x["anio"]), int(x["mes"])) for x in rm})
    r_tabla = defaultdict(dict)
    for x in rm:
        r_tabla[x["nodo"]][(int(x["anio"]), int(x["mes"]))] = int(x["n"])
    serv = int(tar.get("servicios") or 0)
    return {"tar": tar, "arpu": float(tar.get("monto") or 0) / serv if serv else 0, "pct": lambda n: f"{(int(n or 0) / serv * 100 if serv else 0):.1f}",
            "mensual": mensual, "g_cant": _linea(mensual, ["instalados", "suspendidos", "retirados"]), "g_costo": _linea(mensual, ["costo_mensual"]),
            "semanal": list(semanal.values()), "estados": estados, "planes": planes[:15], "vend": vend,
            "planes_todos": planes, "vend_todos": vend_todos, "equipos": equipos, "routers": routers,
            "r_meses": [{"k": k, "t": f"{MESES[k[1]][:3]} {str(k[0])[2:]}"} for k in r_meses] if len(r_meses) > 1 else [],
            "r_tabla": r_tabla, "todos_anios": anio == "all"}


def _param_kpi(anio: str, mes: str):
    anios = [int(x["y"]) for x in filas("SELECT DISTINCT YEAR(instalado) y FROM tblservicios WHERE instalado IS NOT NULL AND instalado<>'0000-00-00' ORDER BY y DESC")] \
        or [date.today().year]
    if anio != "all":
        anio = int(anio) if str(anio).isdigit() and int(anio) in anios else (date.today().year if date.today().year in anios else anios[0])
    return anio, (int(mes) if str(mes).isdigit() else 0), anios


def _periodo_txt(anio, mes: int) -> str:
    return ("Todos los años" if anio == "all" else str(anio)) + (f" · {MESES[mes]}" if 1 <= mes <= 12 else "")


def _cruzar(la: list[dict], lb: list[dict], clave: str, nombre: str, cant: str) -> list[dict]:
    """Une dos listas del KPI por `clave`: cantidad y monto de cada periodo (0 donde no aparece), de mayor a menor."""
    u = {}
    for lado, lista in (("a", la), ("b", lb)):
        for x in lista:
            y = u.setdefault(x[clave], {"nombre": x[nombre], "a": 0, "b": 0, "ma": 0.0, "mb": 0.0})
            y[lado] += int(x[cant] or 0); y["m" + lado] += float(x["monto"] or 0)
    return sorted((y for y in u.values() if y["a"] or y["b"]), key=lambda y: (-y["a"], -y["b"], str(y["nombre"])))


def _comparar_kpi(k: dict, anio: int, mes: int, anio2: str, mes2: str, corte: bool) -> dict:
    """Periodo elegido (A) frente a otro (B): mes con mes o año con año. Sin B, o si es el mismo, se usa el periodo anterior."""
    mes = mes if 1 <= mes <= 12 else 0
    ant = (anio - 1, 12) if mes == 1 else (anio, mes - 1) if mes else (anio - 1, 0)
    a2 = int(anio2) if str(anio2).isdigit() and 1990 <= int(anio2) <= 2100 else 0
    m2 = (int(mes2) if str(mes2).isdigit() and 1 <= int(mes2) <= 12 else mes) if mes else 0
    b = (a2, m2) if a2 and (a2, m2) != (anio, mes) else ant
    hoy = date.today()
    en_curso = lambda y: y == ((hoy.year, hoy.month) if mes else (hoy.year, 0))  # noqa: E731
    parcial = en_curso((anio, mes)) or en_curso(b)
    tope = hoy if corte and parcial else None
    ka = _datos_kpi(anio, mes, tope) if tope else k
    kb = _datos_kpi(b[0], b[1], tope)
    ret = lambda z: sum(x["retirados"] for x in z["mensual"])  # noqa: E731
    dat = lambda z: {"clientes": int(z["tar"].get("clientes") or 0), "servicios": int(z["tar"].get("servicios") or 0),  # noqa: E731
                     "monto": float(z["tar"].get("monto") or 0), "activos": int(z["tar"].get("activos") or 0),
                     "suspendidos": int(z["tar"].get("suspendidos") or 0), "retirados": ret(z), "arpu": z["arpu"],
                     "p_activos": z["pct"](z["tar"].get("activos")), "p_suspendidos": z["pct"](z["tar"].get("suspendidos"))}
    # los que no están en Personal se distinguen por el DNI o nombre escrito en la ficha
    quien = lambda z: [{**v, "quien": v["nombre"] + (f" ({v['vendedor']})" if v["nombre"] == "No encontrado en Personal" else "")} for v in z["vend_todos"]]  # noqa: E731
    return {"anio": b[0], "mes": b[1], "ta": _periodo_txt(anio, mes), "tb": _periodo_txt(*b), "a": dat(ka), "b": dat(kb),
            "parcial": parcial, "corte": bool(tope), "en_curso": _periodo_txt(hoy.year, hoy.month if mes else 0),
            "hasta": f"el día {hoy.day}" if mes else f"el {hoy.day} de {MESES[hoy.month].lower()}",
            "ant": ant, "pasado": (anio - 1, mes) if mes else None,
            "tablas": [("Router / POP", _cruzar(ka["routers"], kb["routers"], "nodo", "nodo", "servicios")),
                       ("Vendedor", _cruzar(quien(ka), quien(kb), "vendedor", "quien", "servicios")),
                       ("Supervisor / jefe (con su equipo)", _cruzar(ka["equipos"], kb["equipos"], "id", "nombre", "servicios")),
                       ("Plan", _cruzar(ka["planes_todos"], kb["planes_todos"], "plan", "plan", "total"))]}


def _params_comparar(cmp: dict | None) -> dict:
    return {"comp": 1, "anio2": cmp["anio"], "mes2": cmp["mes"] or "", **({"corte": 1} if cmp["corte"] else {})} if cmp else {}


@r.get(BASE + "/kpi")
def kpi(request: Request, anio: str = "", mes: str = "", comp: str = "", anio2: str = "", mes2: str = "", corte: str = ""):
    anio, mes, anios = _param_kpi(anio, mes)
    k = _datos_kpi(anio, mes)
    cmp = _comparar_kpi(k, anio, mes, anio2, mes2, corte == "1") if comp == "1" and anio != "all" else None
    return _pagina(request, "crm_kpi.html", k=k, anio=anio, mes=mes, anios=anios, meses=MESES, periodo=_periodo_txt(anio, mes), exportar=_puede(request, "kpi/exportar"),
                   mes_modo=mes if 1 <= mes <= 12 else date.today().month if anio == date.today().year else 12,  # al pasar de año completo a mes con mes
                   cmp=cmp, sin_cmp=comp == "1" and not cmp, anios2=sorted({*anios, *([cmp["anio"]] if cmp else [])}, reverse=True),
                   csv=f"{BASE}/kpi.csv?{urlencode({'anio': anio, 'mes': mes or '', **_params_comparar(cmp)})}")


@r.get(BASE + "/kpi.csv")
def kpi_csv(request: Request, anio: str = "", mes: str = "", comp: str = "", anio2: str = "", mes2: str = "", corte: str = ""):
    anio, mes, _ = _param_kpi(anio, mes)
    k = _datos_kpi(anio, mes)
    cmp = _comparar_kpi(k, anio, mes, anio2, mes2, corte == "1") if comp == "1" and anio != "all" else None
    periodo = _periodo_txt(anio, mes).replace(" · ", " ")
    out = [["KPI clientes", periodo], []]
    if cmp:
        num = lambda v: f"{v:.2f}" if isinstance(v, float) else v  # noqa: E731
        nota = f" (hasta {cmp['hasta']})" if cmp["corte"] else ""
        out += [["Comparación" + nota], ["Indicador", cmp["ta"], cmp["tb"], "Diferencia"]]
        out += [[t, num(cmp["a"][c]), num(cmp["b"][c]), num(cmp["a"][c] - cmp["b"][c])] for t, c in (
            ("Clientes", "clientes"), ("Servicios instalados", "servicios"), ("Costo", "monto"), ("Activos", "activos"), ("Suspendidos", "suspendidos"),
            ("Retirados en el periodo", "retirados"), ("Costo prom. por servicio (ARPU)", "arpu"))]
        for t, lista in cmp["tablas"]:
            out += [[], [t, f"Instalados {cmp['ta']}", f"Instalados {cmp['tb']}", "Diferencia", f"Monto {cmp['ta']}", f"Monto {cmp['tb']}", "Diferencia monto"]]
            out += [[x["nombre"], x["a"], x["b"], x["a"] - x["b"], num(x["ma"]), num(x["mb"]), num(x["ma"] - x["mb"])] for x in lista]
        out += [[], [f"Detalle de {periodo}"]]
    out += [["Año", "Mes", "Instalados", "Suspendidos", "Retirados", "Neto", "Costo mensual"]]
    out += [[x["anio"], MESES[int(x["mes"])], x["instalados"], x["suspendidos"], x["retirados"], x["neto"], f"{float(x['costo_mensual'] or 0):.2f}"] for x in k["mensual"]]
    out += [[], ["Periodo", "Vendedor / DNI", "Nombre vendedor", "Cliente DNI", "Cliente nombre", "Plan", "Instalado", "Costo"]]
    for v in k["vend"]:
        for x in v["detalle"]:
            out.append([periodo, v["vendedor"], v["nombre"], x["cliente_dni"] or "", x["cliente_nombre"] or "", x["cliente_plan"] or "",
                        f"{x['instalado']:%d/%m/%Y}" if x["instalado"] else "", f"{float(x['costo'] or 0):.2f}"])
    return _csv(f"kpi_clientes_{periodo.replace(' ', '_')}.csv", out)


# ================================================================ PERSONAL (RRHH)
def _vigencia_licencia(vence):
    if not vence:
        return "Sin fecha", "#8a96a3", None
    dias = (vence - date.today()).days
    try:
        from . import carros
        aviso = carros._aviso_dias()
    except Exception:  # noqa: BLE001
        aviso = 30
    return ("Vencida", "#ff5b57", dias) if dias < 0 else ("Por vencer", "#f59c1a", dias) if dias <= aviso else ("Vigente", "#00acac", dias)


def _vehiculos_de() -> dict:
    """{id de personal: [vehículos de Carros que tiene asignados]}."""
    out = defaultdict(list)
    try:
        for v in filas("SELECT id, placa, marca, modelo, chofer_id FROM iw_car_vehiculos WHERE chofer_id IS NOT NULL ORDER BY placa"):
            out[int(v["chofer_id"])].append(v)
    except Exception:  # noqa: BLE001  (sin módulo Carros)
        pass
    return out


def migrar_choferes_de_carros() -> dict:
    """Una sola vez: pasa a Personal la licencia de los choferes que estaban en Carros (cruce por DNI), copia su licencia escaneada y
    reapunta los vehículos al id de Personal. Los choferes sin ficha en Personal quedan sin asignar (se informa cuáles)."""
    import shutil
    tablas()
    if valor("SELECT valor FROM iw_ajustes WHERE clave='crm_choferes_migrados'") == "1":
        return {"ya": True}
    try:
        chs = filas("SELECT * FROM iw_car_choferes")
    except Exception:  # noqa: BLE001
        return {"sin_carros": True}
    pers = {(x["dni"] or "").strip(): x for x in filas("SELECT id, dni, brevete_archivo FROM iw_crm_personal")}
    mapa, sin = {}, []
    with engine.begin() as c:
        for ch in chs:
            p = pers.get((ch["dni"] or "").strip()) if ch["dni"] else None
            if not p:
                sin.append(ch["nombre"])
                continue
            mapa[int(ch["id"])] = int(p["id"])
            arch = p["brevete_archivo"] or ""
            if ch["licencia_archivo"]:
                src = os.path.join("/archivos/carros", ch["licencia_archivo"])
                if os.path.isfile(src):
                    os.makedirs(ARCHIVOS + "/brevetes", exist_ok=True)
                    nombre = f"{p['dni'].strip()}-carros{os.path.splitext(src)[1].lower()}"
                    shutil.copy2(src, f"{ARCHIVOS}/brevetes/{nombre}")
                    arch = "brevetes/" + nombre
            c.execute(text("UPDATE iw_crm_personal SET es_chofer=1, brevete_numero=:n, brevete_clase=:cl, brevete_emision=:e, brevete_vence=:v, brevete_notas=:no, "
                           "brevete_archivo=:a WHERE id=:i"),
                      {"n": ch["licencia"] or "", "cl": ch["clase"] or "", "e": ch["licencia_emision"], "v": ch["licencia_vence"], "no": ch["licencia_notas"],
                       "a": arch, "i": p["id"]})
        # vehículos: del id de chofer de Carros al id de Personal (en dos pasos para que no se crucen los números)
        for viejo, nuevo in mapa.items():
            c.execute(text("UPDATE iw_car_vehiculos SET chofer_id=:n WHERE chofer_id=:v"), {"n": -nuevo, "v": viejo})
        c.execute(text("UPDATE iw_car_vehiculos SET chofer_id=NULL WHERE chofer_id > 0"))
        c.execute(text("UPDATE iw_car_vehiculos SET chofer_id=-chofer_id WHERE chofer_id < 0"))
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('crm_choferes_migrados', '1')"))
    return {"pasados": len(mapa), "sin_ficha": sin}


def _tipos(activos=True):
    tablas()
    return filas("SELECT id, slug, nombre, activo FROM iw_crm_personal_tipos" + (" WHERE activo=1" if activos else "") + " ORDER BY nombre")


def _grupo_pago():
    return ("Cuenta de pago", [
        Campo("banco_sel", "Banco", "select", [("", "— Sin cuenta —")] + [(b, b) for b in BANCOS] + [("__otro", "Otro (escribir nombre)")]),
        Campo("banco_otro", "Nombre del banco (si es otro)"),
        Campo("cuenta_tipo", "Tipo de cuenta", "select", [("", "—"), ("Ahorros", "Ahorros"), ("Corriente", "Corriente"), ("Sueldo", "Cuenta sueldo")]),
        Campo("cuenta_numero", "Nº de cuenta"), Campo("cci", "CCI (20 dígitos)", placeholder="00219300123456789012", nota="Código de Cuenta Interbancario: 20 dígitos"),
        Campo("cuenta_titular", "Titular (si es distinto)", placeholder="Vacío = la misma persona")])


def _grupo_rem():
    areas = [x["area"] for x in filas("SELECT DISTINCT area FROM iw_crm_personal WHERE area<>'' ORDER BY area")]
    return ("Remuneración", [
        Campo("area", "Área (agrupa en la hoja de pagos)", placeholder="PeXT, PiNT, Oficina, Ventas…", nota=("En uso: " + ", ".join(areas)) if areas else ""),
        Campo("bruto", "Sueldo bruto mensual", "numero", prefijo="S/."),
        Campo("descuentos_ley", "Descuentos de ley", "select", [("1", "Sí: AFP/ONP y EsSalud (planilla)"), ("0", "No (externo / recibo por honorarios)")]),
        Campo("afp_pct", "AFP/ONP (%)", "numero", sufijo="%"), Campo("essalud_pct", "EsSalud (%)", "numero", sufijo="%", nota="Costo de la empresa; no se descuenta"),
        Campo("combo", "Combo / bono fijo mensual", "numero", prefijo="S/."),
        Campo("quincena", "Monto de quincena", "numero", prefijo="S/.", nota="0 = no cobra quincena, todo a fin de mes")])


def _grupos_personal(titulo="Datos de identidad", con_pago=False, con_rem=False, con_rol=True, grupos_mando=None):
    g = _grupos_base()
    if not con_rol:
        # supervisor / jefe con ficha: solo equipo, jornada, turno y restricciones (de los equipos de su rama)
        g = [(_grupo_turno(grupos_mando) if x[0] == "Rol ERP, equipo y turno" else x) for x in g
             if x[0] != "Rol ERP, equipo y turno" or grupos_mando is not None]
    return g[:3] + ([_grupo_pago()] if con_pago else []) + ([_grupo_rem()] if con_rem else []) + g[3:]


def _empresas_ruc():
    """Julio 18/12: el RUC de la ficha se elige de las empresas registradas en ERP › Empresas (RUC)."""
    from . import rrhh_docs
    try:
        rrhh_docs.tablas()
        return [("", "Sin empresa")] + [(e["ruc"], f"{e['ruc']} · {(e['nombre_corto'] or e['razon_social'] or '').strip()}".rstrip(" ·"))
                                        for e in filas("SELECT ruc, razon_social, nombre_corto FROM iw_rrhh_empresas ORDER BY activa DESC, nombre_corto, razon_social")]
    except Exception:  # noqa: BLE001
        return [("", "Sin empresa")]


def _grupos_base():
    return [("Datos de identidad", [Campo("dni", "DNI", requerido=True), Campo("nombre", "Nombre completo", requerido=True),
                                    Campo("fecha_nacimiento", "Fecha de nacimiento", "fecha")]),
            ("Contacto", [Campo("celular", "Celular"), Campo("telefono", "Teléfono"), Campo("correo", "Correo", "correo"), Campo("direccion", "Dirección")]),
            ("Datos laborales", [Campo("tipo_id", "Tipo de personal", "select", [(str(t["id"]), t["nombre"]) for t in _tipos()], requerido=True),
                                 Campo("modalidad", "Modalidad", "select", [("", "Sin modalidad")] + [(m, m) for m in MODALIDADES]),
                                 Campo("fecha_ingreso", "Fecha ingreso", "fecha"), Campo("fecha_salida", "Fecha salida", "fecha"),
                                 Campo("activo", "Estado", "select", [("1", "Activo"), ("0", "Inactivo")]),
                                 Campo("ruc_empresa", "RUC de empresa", "select", _empresas_ruc(),
                                       tip="Empresa con la que está contratado. Se registran en ERP › Empresas (RUC); si cambia de empresa, en Boletas se anotan los tramos con fechas")]),
            _grupo_rrhh(),
            ("Indumentaria", [Campo("talla_polo", "Talla polo"), Campo("talla_camisa", "Talla camisa"), Campo("talla_pantalon", "Talla pantalón"),
                              Campo("talla_zapatos", "Talla zapatos")]),
            ("Celular asignado", [Campo("celular_asignado", "Nº de celular asignado (empresa)", placeholder="9XXXXXXXX 9XXXXXXXX",
                                        tip="Celular(es) de la empresa que tiene esta persona; si son varios, sepáralos con un espacio. Cada cambio queda en el historial."),
                                  Campo("cel_equipo", "Equipo celular asignado", "check"),
                                  Campo("cel_equipo_obs", "Observaciones del equipo", "area", placeholder="Marca y modelo, IMEI, accesorios (cargador, funda), estado, fecha de entrega…")]),
            ("Brevete / licencia de conducir", [
                Campo("es_chofer", "¿Es chofer?", "select", [("0", "No"), ("1", "Sí (aparece en Carros › Choferes)")]),
                Campo("brevete_numero", "Nº de licencia"), Campo("brevete_clase", "Clase / categoría", placeholder="A-I"),
                Campo("brevete_emision", "Emisión", "fecha"), Campo("brevete_vence", "Vencimiento", "fecha"),
                Campo("brevete_notas", "Observaciones de la licencia", "area"),
                Campo("brevete", "Licencia escaneada (PDF o imagen)", "archivo", placeholder=".pdf,image/*", nota="PDF o imagen. Máximo 6 MB.")])]


def _grupo_rrhh():
    """Rol, jefe a cargo, equipo o cuadrilla, jornada y turno (RRHH › Equipos, Ruta semanal y Asistencia los usan)."""
    from . import rrhh
    rrhh.tablas()
    jefes = filas("SELECT id, nombre, rol FROM iw_crm_personal WHERE interno=0 AND activo=1 ORDER BY nombre")
    # también puede ser jefe de apoyo quien ya tiene gente a cargo, tenga el rol que tenga
    con_gente = {int(x["jefe_id"]) for x in filas("SELECT DISTINCT jefe_id FROM iw_crm_personal WHERE jefe_id IS NOT NULL AND activo=1")}
    grupos = filas("SELECT id, tipo, nombre FROM iw_rrhh_grupos WHERE activo=1 ORDER BY tipo DESC, nombre")
    return ("Rol ERP, equipo y turno", [
        Campo("rol", "Rol", "select", [("", "Sin rol")] + list(rrhh.ROLES.items())),
        Campo("jefe_id", "Jefe o supervisor a cargo", "select", [("", "— Nadie —")] + [
            (str(x["id"]), x["nombre"] + (f" ({rrhh.ROLES.get(x['rol'], '')})" if x["rol"] else "")) for x in jefes]),
        Campo("jefes_apoyo", "Jefes de apoyo (también trabaja para)", "casillas", [
            (str(x["id"]), x["nombre"] + (f" ({rrhh.ROLES.get(x['rol'], '')})" if x["rol"] else "")) for x in jefes
            if x["rol"] in ("supervisor", "jefe_ventas", "jefe_planta", "admin_erp", "lider_cuadrilla", "coordinador") or int(x["id"]) in con_gente],
              tip="Si trabaja para dos áreas (p. ej. planta interna e instalaciones), marca aquí al otro jefe: también lo verá a su cargo. "
                  "Su jefe principal sigue siendo el de arriba."),
        Campo("grupo_id", "Equipo de ventas o cuadrilla", "select", [("", "— Ninguno —")] + [
            (str(x["id"]), ("Cuadrilla · " if x["tipo"] == "cuadrilla" else "Equipo · ") + x["nombre"]) for x in grupos]),
        Campo("apoyo", "También apoya a (equipos de apoyo)", "casillas", [
            (str(x["id"]), ("Cuadrilla · " if x["tipo"] == "cuadrilla" else "Equipo · ") + x["nombre"]) for x in grupos],
              tip="Sale también en la Ruta semanal y en la lista de esos equipos. Su asistencia, jefe, ventas y metas siguen en su equipo principal."),
        Campo("jornada", "Jornada", "select", [("", "—")] + [(j, j) for j in rrhh.JORNADAS]),
        Campo("turno", "Turno habitual", "select", [("", "—")] + [(t, t) for t in rrhh.TURNOS]),
        Campo("horario_estudios", "Horario de estudios u otras restricciones", placeholder="Ej. estudia lunes a viernes hasta las 12:30"),
        Campo("operador_id", "Usuario del sistema", "select", [("", "— Sin usuario —")] + [
            (str(x["id"]), f"{x['nombre']} ({x['username']})") for x in filas("SELECT id, nombre, username FROM login WHERE estado=1 ORDER BY nombre")],
              tip="Con este usuario la persona entra al sistema y ve sus propias ventas (ERP › Vendedor) o las de su equipo (ERP › Supervisor)")])


def _grupo_turno(grupos):
    from . import rrhh
    todos = filas("SELECT id, tipo, nombre FROM iw_rrhh_grupos WHERE activo=1 ORDER BY tipo DESC, nombre")
    return ("Equipo y turno", [
        Campo("grupo_id", "Equipo de ventas o cuadrilla", "select", [("", "— Ninguno —")] + [
            (str(x["id"]), ("Cuadrilla · " if x["tipo"] == "cuadrilla" else "Equipo · ") + x["nombre"]) for x in grupos]),
        Campo("apoyo", "También apoya a (equipos de apoyo)", "casillas", [
            (str(x["id"]), ("Cuadrilla · " if x["tipo"] == "cuadrilla" else "Equipo · ") + x["nombre"]) for x in todos],
              tip="Sale también en la Ruta semanal y en la lista de esos equipos. Su asistencia, jefe, ventas y metas siguen en su equipo principal."),
        Campo("jornada", "Jornada", "select", [("", "—")] + [(j, j) for j in rrhh.JORNADAS]),
        Campo("turno", "Turno habitual", "select", [("", "—")] + [(t, t) for t in rrhh.TURNOS]),
        Campo("horario_estudios", "Horario de estudios u otras restricciones", placeholder="Ej. estudia lunes a viernes hasta las 12:30")])


def _grupos_mando(request):
    """Equipos/cuadrillas que un supervisor o jefe (con ficha) puede asignar a su gente: los que lidera alguien de su rama
    o a los que ya pertenece alguien de su rama. None = no es un mando con ficha (no edita equipo ni turno)."""
    from . import rrhh
    a = _alcance_personal(request)
    if a is None or not a[0]:
        return None
    rama = sorted(a[0])
    lista = ",".join(str(int(i)) for i in rama)
    rrhh.tablas()
    return filas(f"SELECT id, tipo, nombre FROM iw_rrhh_grupos WHERE activo=1 AND (lider_id IN ({lista}) OR id IN "
                 f"(SELECT grupo_id FROM iw_crm_personal WHERE id IN ({lista}) AND grupo_id IS NOT NULL)) ORDER BY tipo DESC, nombre")


def _alcance_personal(request):
    """None = ve todo Personal (Administrador ERP, oficina sin ficha). Si no, (ids de su rama, login) para acotar:
    un supervisor o jefe ve solo su rama (debajo de su rango) y las fichas que él registró."""
    from . import acceso, ventas_campo as vc
    op = request.state.op or {}
    if acceso.es_libre(op) or int(op.get("id") or 0) == 1 or acceso.puede_permiso(op, "crm/campo/admin") or es_rrhh(request):
        return None
    me = vc.yo(request)
    if not me:
        # sin ficha propia: si su tipo de operador es de mando (supervisor, jefe de ventas, jefe de planta) solo ve lo que registró
        perfil = valor("SELECT perfil FROM iw_erp_acceso WHERE login_id=:i", i=int(op.get("id") or 0)) or ""
        return (set(), int(op["id"])) if perfil in _MANDOS else None
    if me["rol"] == "admin_erp":
        return None
    # Julio 17/12: con ficha propia (coordinación, administrativo, sin rol…) solo ve a su gente a cargo (principal o de apoyo) y a sí mismo
    return set(vc.equipo_de(int(me["id"]))), int(op["id"])


_MANDOS = ("supervisor", "jefe_ventas", "jefe_planta")


def _es_admin_erp(request) -> bool:
    from . import acceso
    op = request.state.op or {}
    return acceso.es_libre(op) or int(op.get("id") or 0) == 1 or acceso.puede_permiso(op, "crm/campo/admin")


def es_rrhh(request) -> bool:
    """Recursos humanos (Julio 18/12): ve y edita a todo el personal y su asistencia."""
    from . import acceso
    return acceso.puede_permiso(request.state.op or {}, "crm/rrhh/menu")


def _rol_nuevo(request) -> str:
    """Rol con que queda lo que registra un mando: técnico si es jefe de planta, vendedor en ventas."""
    from . import ventas_campo as vc
    me = vc.yo(request)
    rol = (me or {}).get("rol") or valor("SELECT perfil FROM iw_erp_acceso WHERE login_id=:i", i=vc._op(request)) or ""
    return "tecnico" if rol == "jefe_planta" else "vendedor"


def _rol_editable(request) -> bool:
    """La sección «Rol ERP, equipo y turno» solo la ve y edita el Administrador ERP (y la oficina sin ficha)."""
    return _alcance_personal(request) is None


def _en_alcance(request, pid: int) -> bool:
    a = _alcance_personal(request)
    if a is None or not pid:
        return True
    rama, lid = a
    return pid in rama or bool(valor("SELECT COUNT(*) FROM iw_crm_personal WHERE id=:i AND creado_por=:l", i=pid, l=lid))


def _filtro_personal(request, estado=None):
    q = dict(request.query_params)
    # por defecto solo activos; «todos» = activos e inactivos
    q["estado"] = estado if estado is not None else q.get("estado", "1")
    cond, p = ["p.interno=0"], {}
    al = _alcance_personal(request)
    if al is not None:
        rama, lid = al
        cond.append(f"(p.id IN ({','.join(str(int(x)) for x in rama) or '0'}) OR p.creado_por=:lid_cre)")
        p["lid_cre"] = lid
    for k, col in (("dni", "p.dni"), ("nombre", "p.nombre"), ("celular", "p.celular"), ("correo", "p.correo"), ("direccion", "p.direccion")):
        if q.get(k, "").strip():
            cond.append(f"{col} LIKE :{k}"); p[k] = f"%{q[k].strip()}%"
    if q.get("tipo", "").isdigit():
        cond.append("p.tipo_id=:tipo"); p["tipo"] = int(q["tipo"])
    if q.get("modalidad") == "__vacia":
        cond.append("COALESCE(p.modalidad,'')=''")
    elif q.get("modalidad"):
        cond.append("p.modalidad=:mod"); p["mod"] = q["modalidad"]
    if q.get("estado") in ("0", "1"):
        cond.append("p.activo=:act"); p["act"] = int(q["estado"])
    if q.get("rol") == "__vacio":
        cond.append("p.rol=''")
    elif q.get("rol"):
        cond.append("p.rol=:rol"); p["rol"] = q["rol"]
    if q.get("grupo", "").isdigit():
        cond.append("p.grupo_id=:grupo"); p["grupo"] = int(q["grupo"])
    return filas(f"SELECT p.*, t.nombre tipo, g.nombre grupo, g.tipo grupo_tipo, j.nombre jefe FROM iw_crm_personal p LEFT JOIN iw_crm_personal_tipos t ON t.id=p.tipo_id "
                 f"LEFT JOIN iw_rrhh_grupos g ON g.id=p.grupo_id LEFT JOIN iw_crm_personal j ON j.id=p.jefe_id WHERE {' AND '.join(cond)} "
                 "ORDER BY t.nombre, COALESCE(p.modalidad,''), p.nombre", **p)


@r.get(BASE + "/personal")
def personal(request: Request):
    from . import rrhh
    rrhh.tablas()
    lista = _filtro_personal(request)
    por_tipo, por_mod, ext_tipo = defaultdict(int), defaultdict(int), defaultdict(int)
    for x in lista:
        por_tipo[x["tipo"] or "Sin tipo"] += 1
        if (x.get("modalidad") or "") == "Externo":
            ext_tipo[x["tipo"] or "Sin tipo"] += 1
        por_mod[x["modalidad"] or "Sin modalidad"] += 1
    ventas = {x["v"]: int(x["n"]) for x in filas("SELECT TRIM(Vendedor) v, COUNT(*) n FROM usuarios WHERE TRIM(COALESCE(Vendedor,''))<>'' GROUP BY TRIM(Vendedor)")}
    for x in lista:
        x["ventas"] = ventas.get((x["dni"] or "").strip(), 0)
    veh = _vehiculos_de()
    for x in lista:
        x["chofer"] = None
        if x.get("es_chofer"):
            e, col, _ = _vigencia_licencia(x["brevete_vence"])
            x["chofer"] = {"placas": ", ".join(v["placa"] for v in veh.get(int(x["id"]), [])), "lic": e, "col": col, "vence": x["brevete_vence"]}
    if request.query_params.get("chofer") == "1":
        lista = [x for x in lista if x["chofer"]]
    q = dict(request.query_params)
    q.setdefault("estado", "1")
    # las tarjetas cuentan activos e inactivos con los demás filtros, aunque la lista muestre solo un estado
    todos = lista if q["estado"] not in ("0", "1") else _filtro_personal(request, estado="todos")
    if request.query_params.get("chofer") == "1" and todos is not lista:
        todos = [x for x in todos if x.get("es_chofer")]
    al = _alcance_personal(request)
    return _pagina(request, "crm_personal.html", choferes=sum(1 for x in lista if x["chofer"]), lista=lista,
                   activos=sum(1 for x in todos if x["activo"]), inactivos=sum(1 for x in todos if not x["activo"]),
                   acotado=al is not None,
                   por_tipo=sorted(((t, n, ext_tipo.get(t, 0)) for t, n in por_tipo.items()), key=lambda t: -t[1]), por_mod=sorted(por_mod.items(), key=lambda t: -t[1]), tipos=_tipos(False),
                   modalidades=MODALIDADES, q=q, base=BASE, puede=lambda p: _puede(request, p), roles=rrhh.ROLES,
                   grupos=filas("SELECT id, tipo, nombre FROM iw_rrhh_grupos ORDER BY tipo DESC, nombre"),
                   puede_importar=_puede(request, "personal/importar"), puede_accesos=_puede(request, "personal/accesos"),
                   csv=BASE + "/personal.csv" + ("?" + urlencode(q) if q else ""))


@r.get(BASE + "/personal.csv")
def personal_csv(request: Request):
    from . import rrhh
    rrhh.tablas()
    f = lambda v: f"{v:%d/%m/%Y}" if v else ""  # noqa: E731
    out = [["DNI", "Nombre completo", "Fecha de nacimiento", "Celular", "Teléfono", "Correo", "Dirección", "Tipo de personal", "Modalidad", "Fecha ingreso",
            "Fecha salida", "Talla polo", "Talla camisa", "Talla pantalón", "Talla zapatos", "Es chofer", "Nº licencia", "Clase", "Vence licencia", "Licencia escaneada", "Estado", "Rol", "Jefe a cargo",
            "Equipo o cuadrilla", "Jornada", "Turno"] + (["Banco", "Tipo de cuenta", "Nº de cuenta", "CCI", "Titular"] if _puede(request, "personal/pago") else [])]
    for x in _filtro_personal(request):
        out.append([x["dni"], x["nombre"], f(x["fecha_nacimiento"]), x["celular"], x["telefono"], x["correo"], x["direccion"], x["tipo"] or "", x["modalidad"] or "",
                    f(x["fecha_ingreso"]), f(x["fecha_salida"]), x["talla_polo"], x["talla_camisa"], x["talla_pantalon"], x["talla_zapatos"],
                    "Sí" if x.get("es_chofer") else "No", x.get("brevete_numero") or "", x.get("brevete_clase") or "", f(x.get("brevete_vence")),
                    "Sí" if x["brevete_archivo"] else "No", "Activo" if x["activo"] else "Inactivo", ROLES_TXT().get(x["rol"], ""), x["jefe"] or "",
                    x["grupo"] or "", x["jornada"], x["turno"]]
                   + ([x["banco"], x["cuenta_tipo"], x["cuenta_numero"], x["cci"], x["cuenta_titular"] or x["nombre"] if x["banco"] else ""]
                      if _puede(request, "personal/pago") else []))
    return _csv(f"personal_{date.today()}.csv", out)


@r.get(BASE + "/personal/nuevo")
@r.get(BASE + "/personal/{pid:int}")
def personal_form(request: Request, pid: int = 0):
    tablas()
    v = fila("SELECT * FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid) if pid else {"activo": "1"}
    if v and pid:
        from . import rrhh
        v["apoyo"] = rrhh.apoyo_de(pid)
        v["jefes_apoyo"] = rrhh.jefes_apoyo_de(pid)
    if pid and v and not _en_alcance(request, pid):
        v = None
    if pid and not v:
        return _ir(BASE + "/personal", error="Personal no encontrado")
    for k in ("fecha_nacimiento", "fecha_ingreso", "fecha_salida", "brevete_emision", "brevete_vence"):
        if v.get(k) and not isinstance(v[k], str):
            v[k] = v[k].isoformat()
    v["activo"] = str(int(v.get("activo") or 0)) if pid else "1"
    v["es_chofer"] = str(int(v.get("es_chofer") or 0))
    con_pago = _puede(request, "personal/pago")
    b = (v.get("banco") or "").strip()
    v["banco_sel"] = b if b in BANCOS else ("__otro" if b else "")
    v["banco_otro"] = "" if b in BANCOS else b
    nota = (f'Licencia escaneada actual: <a href="{BASE}/personal/{pid}/brevete" target="_blank"><i class="fa-regular fa-file-pdf"></i> ver</a>'
            if pid and v.get("brevete_archivo") and _puede(request, "personal/brevete") else "")
    from . import acceso
    import html as _h
    entre = ""
    vs = _vehiculos_de().get(pid, []) if pid else []
    if vs:
        ver = acceso.puede_permiso(request.state.op, "modulos/carros/vehicles_detail")
        entre = ('<div class="aviso" style="margin:0 0 8px"><i class="fa-solid fa-car"></i> <b>Vehículos asignados en Carros:</b> ' + ", ".join(
            (f'<a href="/carros/vehiculos/{x["id"]}" target="_top"><b>{_h.escape(x["placa"])}</b></a>' if ver else f'<b>{_h.escape(x["placa"])}</b>')
            + f' {_h.escape(x["marca"])} {_h.escape(x["modelo"])}' for x in vs) + '</div>')
    js_cargo = ""
    if pid:
        from . import kardex
        bc = kardex.a_cargo_de(pid)
        if bc["items"]:
            entre += (f'<div class="aviso" style="margin:0 0 8px"><i class="fa-solid fa-screwdriver-wrench"></i> <b>Bienes a cargo:</b> '
                      + ", ".join(_h.escape(f'{x["producto"]}' + (f' ×{x["n"]:g}' if x["n"] != 1 else "")) for x in bc["items"][:6])
                      + (f' y {len(bc["items"]) - 6} más' if len(bc["items"]) > 6 else "")
                      + f' · valor <b>S/ {bc["total"]:,.2f}</b> <a href="/almacen/a-cargo/{pid}" target="_top"><i class="fa-solid fa-file-signature"></i> Ver acta</a></div>')
            js_cargo = ("(function(){var s=document.querySelector('[name=activo]');if(!s)return;s.addEventListener('change',function(){if(s.value==='0')"
                        f"alert('Tiene bienes a cargo por S/ {bc['total']:,.2f}. Antes de darle de baja, registra su devolución en Kardex "
                        "o considera ese monto en su liquidación (Ver acta).')})})();")
    if pid and _puede(request, "personal/accesos"):
        from . import accesos
        ai = accesos.info(pid)
        if ai:
            tipo = "solo ERP" if ai["solo_erp"] else "operador del sistema"
            entre += (f'<div class="aviso" style="margin:0 0 8px"><i class="fa-solid fa-key"></i> <b>Acceso al sistema:</b> usuario '
                      f'<b>{_h.escape(ai["username"])}</b> ({tipo}, {"habilitado" if ai["estado"] else "deshabilitado"})'
                      + (' · <span style="color:#a86b00">aún no cambia su contraseña inicial</span>' if ai["cambiar_clave"] else "")
                      + (f' <button class="btn" style="height:22px;margin-left:6px" formaction="{BASE}/personal/{pid}/acceso" formmethod="post" '
                         f'formnovalidate name="accion" value="restablecer" onclick="return confirm(\'¿Restablecer la contraseña a su DNI?\')">'
                         f'Restablecer contraseña</button>' if ai["solo_erp"] is not None else "") + '</div>')
        else:
            entre += (f'<div class="aviso" style="margin:0 0 8px"><i class="fa-solid fa-key"></i> <b>Acceso al sistema:</b> sin usuario. '
                      f'<button class="btn" style="height:22px;margin-left:6px" formaction="{BASE}/personal/{pid}/acceso" formmethod="post" '
                      f'formnovalidate name="accion" value="crear">Crear usuario (DNI)</button> '
                      f'<a href="{BASE}/personal/accesos" target="_top">o vincular a un operador existente</a></div>')
    if pid and _rol_editable(request):
        cand = _clientes_por_nombre(pid)
        if cand:
            ya = valor("SELECT COUNT(*) FROM usuarios WHERE TRIM(Vendedor)=:d", d=(v.get("dni") or "").strip())
            entre += ('<div class="aviso" style="margin:0 0 8px"><i class="fa-solid fa-link"></i> <b>Clientes con su nombre escrito a mano</b> '
                      f'(ya tiene {ya} por DNI). Marca los que son suyos y pásalos a su DNI:<div style="margin:6px 0">'
                      + "".join(f'<label style="display:inline-flex;gap:4px;margin:2px 14px 2px 0;font-weight:400"><input type="checkbox" name="valor" '
                                f'value="{_h.escape(x["valor"])}"> «{_h.escape(x["valor"])}» · {x["n"]} clientes ({x["activos"]} activos)</label>' for x in cand)
                      + f'</div><button class="btn" style="height:24px" formaction="{BASE}/personal/{pid}/clientes" formmethod="post" formnovalidate '
                        f'onclick="return confirm(\'¿Pasar los clientes marcados al DNI de esta persona?\')">Pasar a su DNI</button></div>')
    con_rem = _puede(request, "planilla/editar") and _puede(request, "planilla/montos")
    if not pid:
        v.update({"afp_pct": "13.50", "essalud_pct": "9.00", "descuentos_ley": "1"})
    else:
        v["descuentos_ley"] = str(int(v.get("descuentos_ley") or 0))
    con_rol = _rol_editable(request)
    gm = None if con_rol else _grupos_mando(request)
    if gm is not None and v.get("grupo_id") and str(v["grupo_id"]) not in {str(x["id"]) for x in gm}:
        gm = gm + filas("SELECT id, tipo, nombre FROM iw_rrhh_grupos WHERE id=:i", i=int(v["grupo_id"]))
    gr = _grupos_personal(con_pago=con_pago, con_rem=con_rem, con_rol=con_rol, grupos_mando=gm)
    v["cel_equipo_obs"] = v.get("cel_equipo_obs") or ""
    v["ruc_empresa"] = v.get("ruc_empresa") or ""
    if pid:
        hist = filas("SELECT g.fecha, g.antes, g.despues, l.nombre op FROM iw_crm_personal_cel_log g LEFT JOIN login l ON l.id=g.operador "
                     "WHERE g.personal_id=:p ORDER BY g.id DESC LIMIT 20", p=pid)
        for _, cs in gr:
            for c_ in cs:
                if c_.nombre == "celular_asignado":
                    c_.ayuda = ("Historial: " + " · ".join(f"{h['fecha']:%d/%m/%Y %H:%M} {h['op'] or ''}: {h['antes'] or '(vacío)'} → {h['despues'] or '(vacío)'}"
                                                         for h in hist)) if hist else "Sin cambios registrados todavía."
    nombres = [n for n, _ in gr]
    if not con_rol and not pid:
        entre += ('<div class="aviso" style="margin:0 0 8px"><i class="fa-solid fa-user-plus"></i> Queda como <b>' + ("técnico" if _rol_nuevo(request) == "tecnico" else "vendedor") + ' a tu cargo</b>. '
                  'El rol y el usuario los ajusta el Administrador ERP' + ('; el equipo y el turno, tú.' if gm is not None else '.') + '</div>')
    abiertos = [0, 2] + ([nombres.index("Rol ERP, equipo y turno")] if con_rol else [nombres.index("Equipo y turno")] if gm is not None else []) + ([nombres.index("Brevete / licencia de conducir")] if v.get("es_chofer") == "1" else [])
    return _pagina(request, "form.html", titulo="Editar personal" if pid else "Registrar personal", grupos=gr, valores=v, entre_html=entre,
                   volver=BASE + "/personal", dos_col=True, ancho=["direccion"], boton="Guardar", nota=nota, acordeon=True, abiertos=abiertos,
                   extra_js=_JS_DNI.replace("__ID__", str(pid)) + _JS_CEL + js_cargo)


# ---------------------------------------------------------------- cruce con Clientes (usuarios.Vendedor = DNI del vendedor)
def _norm(s: str) -> list[str]:
    import unicodedata
    s = unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode().upper()
    return ["".join(ch for ch in w if ch.isalnum()) for w in s.split() if any(ch.isalnum() for ch in w)]


_NO_PERSONA = {"OFICINA", "SIN", "VENDEDOR", "NINGUNO", "WEB", "PAGINA", "FACEBOOK", "PORTAL", "LA", "EL", "DE"}


def _clientes_por_nombre(pid: int) -> list[dict]:
    """Valores de Clientes › Vendedor escritos a mano que parecen el nombre de esta persona
    (todas sus palabras están en el nombre de la ficha, sin tildes). Se proponen para pasarlos a su DNI."""
    p = fila("SELECT nombre, dni FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
    if not p or not (p["dni"] or "").isdigit():
        return []
    nom = set(_norm(p["nombre"]))
    dnis = {str(x["dni"]).strip() for x in filas("SELECT dni FROM iw_crm_personal WHERE interno=0")}
    out = []
    for x in filas("SELECT TRIM(Vendedor) v, COUNT(*) n, SUM(estado='ACTIVO') act FROM usuarios WHERE TRIM(COALESCE(Vendedor,''))<>'' GROUP BY TRIM(Vendedor)"):
        v = x["v"] or ""
        if v in dnis or v.isdigit():
            continue
        w = [t for t in _norm(v) if len(t) >= 3]
        if w and not (set(w) & _NO_PERSONA) and set(w) <= nom:
            out.append({"valor": v, "n": int(x["n"]), "activos": int(x["act"] or 0)})
    return sorted(out, key=lambda t: -t["n"])


def _enlazar_ventas(pid: int):
    """Ventas del ERP que llegaron con este DNI de vendedor antes de que existiera su ficha: se enlazan."""
    from . import ventas_campo
    ventas_campo.tablas()
    p = fila("SELECT dni FROM iw_crm_personal WHERE id=:i", i=pid)
    if p and (p["dni"] or "").strip():
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ventas SET vendedor_id=:p WHERE vendedor_id IS NULL AND TRIM(vendedor_dni)=:d"),
                      {"p": pid, "d": p["dni"].strip()})


@r.post(BASE + "/personal/{pid:int}/clientes")
async def personal_clientes(request: Request, pid: int):
    """Pasa los clientes marcados (Vendedor escrito a mano) al DNI de la persona."""
    if not _rol_editable(request) or not _en_alcance(request, pid):
        return _ir(f"{BASE}/personal/{pid}", error="Solo el Administrador ERP enlaza clientes")
    form = await request.form()
    p = fila("SELECT nombre, dni FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
    validos = {x["valor"] for x in _clientes_por_nombre(pid)}
    elegidos = [v for v in form.getlist("valor") if v in validos]
    if not p or not elegidos:
        return _ir(f"{BASE}/personal/{pid}", error="Marca al menos un nombre")
    total = 0
    with engine.begin() as c:
        for v in elegidos:
            total += c.execute(text("UPDATE usuarios SET Vendedor=:d WHERE TRIM(Vendedor)=:v"), {"d": p["dni"].strip(), "v": v}).rowcount
    crud.log(0, _op(request), f"ERP Personal: {total} clientes con vendedor «{'», «'.join(elegidos)}» pasan al DNI {p['dni']} ({p['nombre']})")
    return _ir(f"{BASE}/personal/{pid}", ok=f"{total} clientes quedaron con el DNI de {p['nombre']}")


_JS_CEL = r"""
(function(){const k=document.querySelector('input[name=cel_equipo]'),o=document.querySelector('textarea[name=cel_equipo_obs]');if(!k||!o)return;
let w=o;while(w.parentElement&&!w.parentElement.querySelector('input[name=cel_equipo]'))w=w.parentElement;
const f=()=>{w.style.display=k.checked?'':'none'};k.addEventListener('change',f);f()})();
"""
_JS_DNI = r"""
(function(){const d=document.querySelector('input[name=dni]'),n=document.querySelector('input[name=nombre]');if(!d)return;
const w=document.createElement('div');w.className='ig';d.parentNode.insertBefore(w,d);w.appendChild(d);
const b=document.createElement('button');b.type='button';b.className='btn';b.title='Validar DNI (RENIEC)';b.innerHTML='<i class="fa-solid fa-magnifying-glass"></i>';w.appendChild(b);
const m=document.createElement('div');m.style.cssText='font-size:11.5px;margin-top:4px';w.after(m);
async function validar(auto){const v=d.value.replace(/\D/g,'');if(v.length!==8){if(!auto){m.style.color='#e05545';m.textContent='El DNI debe tener 8 dígitos'}return}
b.disabled=true;b.innerHTML='<i class="fa-solid fa-spinner fa-spin"></i>';const fd=new FormData();fd.append('dni',v);fd.append('id','__ID__');
try{const r=await (await fetch('/erp/personal/validar-dni',{method:'POST',body:fd})).json();
 if(r.estado==='ok'){const nom=(r.data.nombre||'').toUpperCase();m.style.color='#2e7d32';m.textContent='✓ RENIEC: '+nom;
  if(!n.value.trim()||!auto)n.value=nom;}else{m.style.color='#e05545';m.textContent=r.salida||'No se pudo validar'}
 if(r.existe){m.style.color='#e05545';m.textContent='Ya existe en Personal: '+r.existe.nombre}
}catch(e){m.style.color='#e05545';m.textContent='No se pudo validar (sin conexión)'}finally{b.disabled=false;b.innerHTML='<i class="fa-solid fa-magnifying-glass"></i>'}}
b.onclick=()=>validar(false);d.addEventListener('change',()=>{if(!n.value.trim())validar(true)});
d.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();validar(false)}});})();
"""


@r.post(BASE + "/personal/nuevo")
@r.post(BASE + "/personal/{pid:int}")
async def personal_guardar(request: Request, pid: int = 0):
    form = await request.form()
    try:
        con_pago = _puede(request, "personal/pago")
        con_rem = _puede(request, "planilla/editar") and _puede(request, "planilla/montos")
        if pid and not _en_alcance(request, pid):
            raise ValueError("Esa persona no está a tu cargo")
        con_rol = _rol_editable(request)
        gm = None if con_rol else _grupos_mando(request)
        d = crud.valores_form([c for _, cs in _grupos_personal(con_pago=con_pago, con_rem=con_rem, con_rol=con_rol, grupos_mando=gm) for c in cs], form)
        if con_rem:
            from decimal import Decimal, InvalidOperation
            for k in ("bruto", "afp_pct", "essalud_pct", "combo", "quincena"):
                try:
                    d[k] = Decimal(str(d.get(k) or "0").replace(",", "")).quantize(Decimal("0.01"))
                except InvalidOperation:
                    raise ValueError("Monto no válido en Remuneración") from None
                if d[k] < 0:
                    raise ValueError("Los montos de Remuneración no pueden ser negativos")
            d["descuentos_ley"] = 1 if str(d.get("descuentos_ley")) == "1" else 0
            d["area"] = " ".join((d.get("area") or "").split())[:30]
            if d["afp_pct"] > 100 or d["essalud_pct"] > 100:
                raise ValueError("Los porcentajes deben estar entre 0 y 100")
        if con_pago:
            sel, otro = d.pop("banco_sel", ""), " ".join((d.pop("banco_otro", "") or "").split())[:60]
            if sel == "__otro" and not otro:
                raise ValueError("Escribe el nombre del banco")
            d["banco"] = otro if sel == "__otro" else sel
            d["cuenta_numero"] = "".join((d.get("cuenta_numero") or "").split())[:30]
            d["cci"] = "".join(ch for ch in (d.get("cci") or "") if ch.isdigit())
            if d["cci"] and len(d["cci"]) != 20:
                raise ValueError(f"El CCI debe tener 20 dígitos (tiene {len(d['cci'])})")
            if (d["cuenta_numero"] or d["cci"]) and not d["banco"]:
                raise ValueError("Elige el banco de la cuenta")
            if not d["banco"]:
                d["cuenta_tipo"] = d["cuenta_numero"] = d["cci"] = d["cuenta_titular"] = ""
        d["dni"] = "".join((d.get("dni") or "").split())
        d["nombre"] = " ".join((d.get("nombre") or "").split()).upper()
        if not d["dni"] or not d["nombre"]:
            raise ValueError("DNI y nombre completo son obligatorios")
        if set(d["dni"]) == {"0"}:
            raise ValueError("Ese DNI está reservado para registros internos")
        if valor("SELECT COUNT(*) FROM iw_crm_personal WHERE dni=:d AND id<>:i", d=d["dni"], i=pid):
            raise ValueError(f"El DNI {d['dni']} ya está registrado")
        d["tipo_id"] = int(d.get("tipo_id") or 0)
        if not valor("SELECT COUNT(*) FROM iw_crm_personal_tipos WHERE id=:i", i=d["tipo_id"]):
            raise ValueError("Elige el tipo de personal")
        d["modalidad"] = d.get("modalidad") if d.get("modalidad") in MODALIDADES else None
        for k in ("fecha_nacimiento", "fecha_ingreso", "fecha_salida", "brevete_emision", "brevete_vence"):
            try:
                d[k] = date.fromisoformat(d[k][:10]) if d.get(k) else None
            except ValueError:
                raise ValueError("Fecha no válida") from None
        from . import rrhh
        if not con_rol:
            # supervisor / jefe: no toca rol, jefe, equipo, turno ni usuario; lo nuevo queda a su cargo
            # (vendedor si es de ventas, técnico si es jefe de planta)
            from . import ventas_campo as vc
            propios = {k: d.get(k) for k in ("grupo_id", "jornada", "turno", "horario_estudios", "apoyo")}
            if pid:
                actual = fila("SELECT rol, jefe_id, grupo_id, jornada, turno, horario_estudios, operador_id FROM iw_crm_personal WHERE id=:i", i=pid)
                d.update({k: actual[k] for k in actual})
            else:
                me = vc.yo(request) or {}
                d.update(rol=_rol_nuevo(request), jefe_id=str(me.get("id") or ""), grupo_id=str(me.get("grupo_id") or ""), jornada="", turno="",
                         horario_estudios="", operador_id="")
            if gm is not None:
                # el mando sí decide equipo (de los suyos), jornada, turno y restricciones
                permitidos = {str(x["id"]) for x in gm}
                g = str(propios.get("grupo_id") or "")
                if g and g not in permitidos and g != str(d.get("grupo_id") or ""):
                    raise ValueError("Ese equipo no es de tu grupo")
                d.update(grupo_id=g, jornada=propios.get("jornada") or "", turno=propios.get("turno") or "",
                         horario_estudios=propios.get("horario_estudios") or "")
        d["rol"] = d.get("rol") if d.get("rol") in rrhh.ROLES else ""
        if d["rol"] == "admin_erp" and not _es_admin_erp(request):
            antes = valor("SELECT rol FROM iw_crm_personal WHERE id=:i", i=pid) if pid else ""
            if antes != "admin_erp":
                raise ValueError("Solo el Administrador ERP puede dar el rol Administrador ERP")
        d["jornada"] = d.get("jornada") if d.get("jornada") in rrhh.JORNADAS else ""
        d["turno"] = d.get("turno") if d.get("turno") in rrhh.TURNOS else ""
        d["horario_estudios"] = " ".join((d.get("horario_estudios") or "").split())[:255]
        d["jefe_id"] = int(d["jefe_id"]) if str(d.get("jefe_id") or "").isdigit() else None
        if d["jefe_id"] and pid and d["jefe_id"] == pid:
            raise ValueError("Una persona no puede ser su propio jefe")
        if d["jefe_id"] and not d["rol"]:
            # sin rol: toma el que corresponde a su jefe (técnico si lo pone a cargo de un jefe de planta, vendedor si de un mando de ventas)
            rj = valor("SELECT rol FROM iw_crm_personal WHERE id=:i", i=d["jefe_id"]) or ""
            d["rol"] = {"jefe_planta": "tecnico", "supervisor": "vendedor", "jefe_ventas": "vendedor"}.get(rj, "")
        d["grupo_id"] = int(d["grupo_id"]) if str(d.get("grupo_id") or "").isdigit() else None
        d["operador_id"] = int(d["operador_id"]) if str(d.get("operador_id") or "").isdigit() else None
        if d["operador_id"] and valor("SELECT COUNT(*) FROM iw_crm_personal WHERE operador_id=:o AND id<>:i", o=d["operador_id"], i=pid):
            raise ValueError("Ese usuario del sistema ya está vinculado a otra persona")
        d["activo"] = 1 if str(d.get("activo")) == "1" else 0
        d["es_chofer"] = 1 if str(d.get("es_chofer")) == "1" else 0
        if not d["es_chofer"] and pid and _vehiculos_de().get(pid):
            raise ValueError("Tiene vehículos asignados en Carros: quita la asignación antes de desmarcarlo como chofer")
        up = form.get("brevete")
        if up is not None and getattr(up, "filename", ""):
            datos = up.file.read()
            ext = os.path.splitext(up.filename)[1].lower()
            if ext not in (".pdf", ".jpg", ".jpeg", ".png", ".webp") or (ext == ".pdf" and datos[:4] != b"%PDF"):
                raise ValueError("La licencia debe ser un PDF válido o una imagen (JPG, PNG, WEBP)")
            if len(datos) > 6 * 1024 * 1024:
                raise ValueError("El archivo no debe superar 6 MB")
            os.makedirs(ARCHIVOS + "/brevetes", exist_ok=True)
            nombre = f"{d['dni']}-{datetime.now():%Y%m%d%H%M%S}{ext}"
            with open(f"{ARCHIVOS}/brevetes/{nombre}", "wb") as fh:
                fh.write(datos)
            d["brevete_archivo"] = "brevetes/" + nombre
        d["actualizado"] = datetime.now()
        nuevo = not pid
        if nuevo:
            d["creado_por"] = _op(request)
        apoyo = d.pop("apoyo", None)
        jefes_ap = d.pop("jefes_apoyo", None)
        if not con_rol and gm is None:
            apoyo = None  # sin sección de equipo: no se tocan sus equipos de apoyo
        elif not con_rol:
            apoyo = propios.get("apoyo") or ""
        if "ruc_empresa" in d:
            d["ruc_empresa"] = "".join(ch for ch in str(d.get("ruc_empresa") or "") if ch.isdigit()) or None
            if d["ruc_empresa"] and len(d["ruc_empresa"]) != 11:
                raise ValueError("El RUC de empresa debe tener 11 dígitos")
        if "celular_asignado" in d:
            d["celular_asignado"] = " ".join((d.get("celular_asignado") or "").replace(",", " ").replace(";", " ").replace("/", " ").split())[:80]
        if "cel_equipo" in d:
            d["cel_equipo"] = 1 if d["cel_equipo"] else 0
            d["cel_equipo_obs"] = (d.get("cel_equipo_obs") or "").strip()[:2000] if d["cel_equipo"] else (d.get("cel_equipo_obs") or "").strip()[:2000]
        ant_ = (fila("SELECT celular_asignado, cel_equipo, cel_equipo_obs FROM iw_crm_personal WHERE id=:i", i=pid) or {}) if pid else {}
        cel_antes = ant_.get("celular_asignado") or ""
        pid = crud.guardar("iw_crm_personal", "id", pid, d) if pid else crud.guardar("iw_crm_personal", "id", 0, d)
        if "celular_asignado" in d and d["celular_asignado"] != cel_antes:
            with engine.begin() as c_:
                c_.execute(text("INSERT INTO iw_crm_personal_cel_log (personal_id, antes, despues, operador) VALUES (:p, :a, :d, :o)"),
                           {"p": pid, "a": cel_antes, "d": d["celular_asignado"], "o": _op(request)})
        if "cel_equipo" in d:
            eq = lambda on, ob: ("Equipo: sí" if on else "Equipo: no") + (f" ({ob})" if on and ob else "")  # noqa: E731
            ea, en = eq(int(ant_.get("cel_equipo") or 0), (ant_.get("cel_equipo_obs") or "").strip()), eq(d["cel_equipo"], d["cel_equipo_obs"])
            if ea != en and (pid and ant_ or d["cel_equipo"]):
                with engine.begin() as c_:
                    c_.execute(text("INSERT INTO iw_crm_personal_cel_log (personal_id, antes, despues, operador) VALUES (:p, :a, :d, :o)"),
                               {"p": pid, "a": ea[:255], "d": en[:255], "o": _op(request)})
        if apoyo is not None:
            rrhh.guardar_apoyo(pid, apoyo, d.get("grupo_id"))
        if jefes_ap is not None:
            rrhh.guardar_jefes_apoyo(pid, jefes_ap, d.get("jefe_id"))
        crud.log(0, _op(request), f"ERP Personal: {'creado' if nuevo else 'editado'} {d['nombre']} (DNI {d['dni']})")
        _enlazar_ventas(pid)
        if not nuevo:
            from . import accesos
            accesos.al_guardar_personal(pid, bool(d["activo"]))
    except ValueError as e:
        return _ir(f"{BASE}/personal/{pid or 'nuevo'}", error=str(e))
    if not nuevo and not d["activo"]:
        from . import kardex
        bc = kardex.a_cargo_de(pid)
        if bc["items"]:
            return _ir(BASE + "/personal", ok=f"Personal guardado. Ojo: {d['nombre']} aún tiene bienes a cargo por S/ {bc['total']:,.2f}; "
                                               f"registra su devolución en Kardex o considéralo en su liquidación (acta en /almacen/a-cargo/{pid})")
    return _ir(BASE + "/personal", ok="Personal guardado")


@r.post(BASE + "/personal/validar-dni")
async def personal_validar_dni(request: Request):
    """Mismo validador que usa Inventa ISP para los clientes (Ajustes › General › Validación DNI/RUC)."""
    from fastapi.responses import JSONResponse
    from . import docid
    f = await request.form()
    dni = "".join(ch for ch in (f.get("dni") or "") if ch.isdigit())
    pid = int(f.get("id") or 0)
    if len(dni) != 8:
        return JSONResponse({"estado": "error", "salida": "El DNI debe tener 8 dígitos"})
    res = docid.consultar(dni)
    ya = fila("SELECT id, nombre FROM iw_crm_personal WHERE dni=:d AND id<>:i AND interno=0", d=dni, i=pid)
    if ya:
        res["existe"] = {"id": int(ya["id"]), "nombre": ya["nombre"]}
    return JSONResponse(res)


@r.get(BASE + "/personal/{pid:int}/brevete")
def personal_brevete(request: Request, pid: int):
    x = fila("SELECT dni, brevete_archivo FROM iw_crm_personal WHERE id=:i", i=pid) if _en_alcance(request, pid) else None
    p = ""
    # las licencias subidas antes del cambio de CRM a ERP siguen en /archivos/crm: se busca en las dos carpetas
    for b_ in (ARCHIVOS, "/archivos/crm"):
        base = os.path.realpath(b_)
        q = os.path.realpath(os.path.join(base, (x or {}).get("brevete_archivo") or "-"))
        if x and q.startswith(base + os.sep) and os.path.isfile(q):
            p = q
            break
    if not p:
        return HTMLResponse("Sin brevete", status_code=404)
    ext = os.path.splitext(p)[1].lower()
    tipo = {".pdf": "application/pdf", ".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")
    return FileResponse(p, media_type=tipo, filename=f"brevete_{x['dni']}{ext}", content_disposition_type="inline")


@r.get(BASE + "/personal/{pid:int}/eliminar")
def personal_eliminar_form(request: Request, pid: int):
    x = fila("SELECT nombre, dni FROM iw_crm_personal WHERE id=:i", i=pid) or {}
    return _pagina(request, "form.html", titulo=f"Eliminar personal · {x.get('nombre', '')}", grupos=[("", [Campo("motivo", "Motivo", "area", requerido=True)])],
                   valores={}, volver=BASE + "/personal", boton="Eliminar",
                   nota="Se borra la ficha. Si solo dejó de trabajar, mejor márcalo como Inactivo con su fecha de salida para conservar su historial de ventas.")


@r.post(BASE + "/personal/{pid:int}/eliminar")
async def personal_eliminar(request: Request, pid: int):
    motivo = ((await request.form()).get("motivo") or "").strip()
    x = fila("SELECT nombre, dni FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid) if _en_alcance(request, pid) else None
    if not motivo:
        return _ir(f"{BASE}/personal/{pid}/eliminar", error="Debe indicar motivo")
    if _vehiculos_de().get(pid):
        return _ir(f"{BASE}/personal/{pid}/eliminar", error="Tiene vehículos asignados en Carros: quita la asignación primero")
    from . import kardex
    bc = kardex.a_cargo_de(pid)
    if bc["items"]:
        return _ir(f"{BASE}/personal/{pid}/eliminar", error=f"Tiene bienes a cargo por S/ {bc['total']:,.2f}: registra su devolución en Kardex primero")
    if x:
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_crm_personal WHERE id=:i"), {"i": pid})
        crud.log(0, _op(request), f"ERP Personal: eliminado {x['nombre']} (DNI {x['dni']}). Motivo: {motivo}")
    return _ir(BASE + "/personal", ok="Personal eliminado")


@r.post(BASE + "/personal/tipos/nuevo")
async def tipo_nuevo(request: Request):
    import re
    nombre = " ".join(((await request.form()).get("nombre") or "").split())[:80]
    slug = re.sub(r"[^a-z0-9]+", "-", nombre.lower()).strip("-")[:40]
    if not nombre or not slug:
        return _ir(BASE + "/personal", error="Escribe el nombre del tipo")
    tablas()
    if valor("SELECT COUNT(*) FROM iw_crm_personal_tipos WHERE slug=:s OR nombre=:n", s=slug, n=nombre):
        return _ir(BASE + "/personal", error=f"El tipo «{nombre}» ya existe")
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_crm_personal_tipos (slug, nombre) VALUES (:s, :n)"), {"s": slug, "n": nombre})
    return _ir(BASE + "/personal", ok=f"Tipo «{nombre}» agregado")


@r.post(BASE + "/personal/tipos/{tid:int}/estado")
def tipo_estado(request: Request, tid: int):
    with engine.begin() as c:
        c.execute(text("UPDATE iw_crm_personal_tipos SET activo=1-activo WHERE id=:i"), {"i": tid})
    return _ir(BASE + "/personal", ok="Tipo de personal actualizado")
