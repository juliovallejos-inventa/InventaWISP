"""Alertas por persona (Julio 18/12/2026): un ícono arriba con el número de alertas y la pantalla /alertas.

Cada bloque sale según los PERMISOS del usuario (no por el nombre del rol), así cualquiera a quien se le active un
permiso ve también sus alertas:
- Cobranza y caja (admin, crm/reportes): cuentas por cobrar vencidas, clientes que no pagaron al corte y siguen sin pagar,
  pagos de la empresa vencidos o por vencer (crm/tesoreria).
- Ventas generales (admin, crm/campo/admin, jefatura que ve todo): instaladas del mes contra la meta total, contra el ritmo
  del mes y contra el mes pasado a la misma fecha; preventas esperando validación.
- Mi meta (jefe de ventas, supervisor, vendedor con ficha): avance de su meta (o de su organización), cuánto falta por día,
  comparación con el mes pasado a la misma fecha y quién de su equipo va sin instalaciones.
- Supervisor: zonas sin visitar hace más de 14 días y equipo sin ruta para mañana.
- Almacén: productos bajo el mínimo o agotados, entregas sin «Recibí», recojos por validar.
- Carros: SOAT / revisiones vencidos o por vencer (30 días) y mantenimientos atrasados.
- Técnico: órdenes asignadas, instalaciones de hoy, materiales por recibir, recojos sin marcar y su stock.
Niveles: rojo (urgente), ambar (atención), azul (información), verde (va bien).
"""
import threading
import time
from datetime import date, timedelta

from fastapi import APIRouter, Request

from .db import fila, filas, valor, una_vez

r = APIRouter()
_CACHE: dict[int, tuple[float, list]] = {}
_CALC: set[int] = set()
TTL = 180


def _a(nivel, icono, titulo, detalle="", url="", grupo=""):
    return {"nivel": nivel, "icono": icono, "titulo": titulo, "detalle": detalle, "url": url, "grupo": grupo, "t": TIPO_DE.get((grupo, icono), "")}


import contextvars  # noqa: E402
_FORZAR = contextvars.ContextVar("alertas_forzar", default=False)  # al forzar, se ignoran los permisos (alerta asignada al rol a mano)


def _s(v) -> str:
    return "S/ {:,.2f}".format(float(v or 0))


def _p(op, perm) -> bool:
    from . import acceso
    if _FORZAR.get():
        return True
    return acceso.puede_permiso(op, perm)


def _libre(op) -> bool:
    from . import acceso
    if _FORZAR.get():
        return False
    return acceso.es_libre(op)


def _seguro(f, *a):
    try:
        return f(*a) or []
    except Exception:  # noqa: BLE001 - una alerta que falla no debe romper las demás
        return []


# ---------------------------------------------------------------- cobranza y caja
def _cobranza(op):
    if not (_libre(op) or _p(op, "crm/reportes/menu")):
        return []
    G, out, hoy = "Cobranza", [], date.today()
    x = fila("SELECT COUNT(DISTINCT IF(u.estado='ACTIVO', f.idcliente, NULL)) ca, SUM(IF(u.estado='ACTIVO', f.total, 0)) ta, "
             "COUNT(DISTINCT IF(u.estado='SUSPENDIDO' AND a.fecha_suspendido>=DATE_SUB(CURDATE(), INTERVAL 90 DAY), f.idcliente, NULL)) cs, "
             "SUM(IF(u.estado='SUSPENDIDO' AND a.fecha_suspendido>=DATE_SUB(CURDATE(), INTERVAL 90 DAY), f.total, 0)) ts, "
             "SUM(IF(u.estado='SUSPENDIDO' AND (a.fecha_suspendido IS NULL OR a.fecha_suspendido<DATE_SUB(CURDATE(), INTERVAL 90 DAY)), f.total, 0)) tv, "
             "(SELECT COUNT(*) FROM iw_erp_ordenes o JOIN usuarios u2 ON u2.id=o.cliente_id AND u2.estado='SUSPENDIDO' WHERE o.tipo='recojo' "
             "AND o.estado IN ('pendiente','asignada','en_curso')) rq "
             "FROM facturas f JOIN usuarios u ON u.id=f.idcliente LEFT JOIN tblavisouser a ON a.cliente=u.id "
             "WHERE f.tipo=2 AND f.estado='No pagado' AND f.total>0 AND f.vencimiento<CURDATE() AND u.estado<>'RETIRADO'")
    if x and (x["ca"] or x["cs"]):
        out.append(_a("ambar", "fa-file-invoice-dollar", f"Por cobrar (recuperable): {_s(float(x['ta'] or 0) + float(x['ts'] or 0))}",
                      f"{x['ca']} clientes con servicio ACTIVO tienen facturas vencidas por {_s(x['ta'])} · {x['cs']} suspendidos hace menos de 3 meses deben {_s(x['ts'])}"
                      f" · (suspendidos más antiguos: {_s(x['tv'])}"
                      + (f"; {int(x['rq'])} de ellos requieren recoger el equipo" if x.get("rq") else "") + ")", "/erp/reportes/activos-deuda", G))
    ini = hoy.replace(day=1)
    fin = date(ini.year + (ini.month == 12), ini.month % 12 + 1, 1)
    y = fila("SELECT SUM(f.estado='No pagado') sin, SUM(IF(f.estado='No pagado', f.total, 0)) monto, "
             "SUM(f.estado='No pagado' AND u.estado='SUSPENDIDO') susp, SUM(f.estado='No pagado' AND u.estado='ACTIVO') act, COUNT(*) tot "
             "FROM facturas f JOIN usuarios u ON u.id=f.idcliente LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE f.tipo=2 AND f.estado<>'anulado' "
             "AND f.total>0 AND f.vencimiento>=:i AND f.vencimiento<:f AND DATE_ADD(f.vencimiento, INTERVAL COALESCE(a.corteautomatico,0) DAY)<CURDATE()",
             i=ini, f=fin)
    if y and y["tot"] and y["sin"]:
        out.append(_a("rojo" if int(y["susp"] or 0) > 50 else "ambar", "fa-user-slash",
                      f"{int(y['sin'])} clientes del corte de este mes siguen sin pagar ({_s(y['monto'])})",
                      f"{int(y['susp'] or 0)} suspendidos (prospectos de retiro) · {int(y['act'] or 0)} activos (reactivados sin pagar)",
                      f"/erp/reportes/cobranza?ver=sin_suspendido", G))
    return out


def _facturacion_auto(op):
    """Facturación automática del día: no corrió a su hora o terminó con error (Julio 23/12: los recibos deben salir sí o sí)."""
    if not (_libre(op) or _p(op, "modulos/bcp/crep")):
        return []
    from datetime import datetime
    from . import automatico as au
    h = au._hora("factura")
    ahora = datetime.now()
    if au.modo() != "activo" or not h or (ahora - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M") < f"{ahora:%Y-%m-%d} {h}":
        return []
    x = fila("SELECT id, cantidad, fin, error FROM iw_auto_ejecuciones WHERE fecha=:f AND tarea='factura' AND modo='activo'", f=ahora.date())
    if x and x["fin"] and not x["error"]:
        return []
    que = "no corrió hoy" if not x else ("terminó con error" if x["error"] else "quedó a medias")
    return [_a("rojo", "fa-file-invoice", f"La facturación automática {que}",
               ((x["error"] or "")[:160] if x else f"Debía correr a las {h}") + " · se reintenta sola; también puedes usar «Ejecutar ahora»",
               "/ajustes/facturacion-automatica" + (f"?e={x['id']}" if x else ""), "Cobranza")]


def _equipos(op, me):
    """Equipos por recoger de clientes retirados o con más de 3 meses suspendidos (admin, jefe de ventas, coordinación)."""
    if not (_FORZAR.get() or _libre(op) or (me and me["rol"] in ("admin_erp", "jefe_ventas", "coordinador"))):
        return []
    x = fila("SELECT COUNT(*) n, SUM(u.estado='RETIRADO') ret, SUM(u.estado='SUSPENDIDO') sus, SUM(u.estado='ACTIVO') act, SUM(o.estado='pendiente') sin "
             "FROM iw_erp_ordenes o LEFT JOIN usuarios u ON u.id=o.cliente_id WHERE o.tipo='recojo' AND o.estado IN ('pendiente','asignada','en_curso')")
    if not x or not x["n"]:
        return []
    no = valor("SELECT COUNT(DISTINCT o.cliente_id) FROM iw_erp_ordenes o JOIN iw_recojo_items i ON i.orden_id=o.id WHERE o.tipo='recojo' "
               "AND o.estado='cerrada' AND i.estado='no_entrego' AND YEAR(o.cerrado)=YEAR(CURDATE())") or 0
    return [_a("rojo", "fa-box-archive", f"{int(x['n'])} clientes deben devolver su equipo",
               f"{int(x['ret'] or 0)} retirados · {int(x['sus'] or 0)} suspendidos más de 3 meses · {int(x['sin'] or 0)} sin técnico asignado"
               + (f" · {int(no)} no lo entregaron este año" if no else "") + ".",
               "/erp/recojos?ver=abiertas", "Equipos por recoger")]


def _caja(op):
    if not (_libre(op) or _p(op, "crm/tesoreria/menu")):
        return []
    from . import tesoreria
    it = tesoreria.agenda(7)
    v = [x for x in it if x["alerta"] == "vencido"]
    p = [x for x in it if x["alerta"] == "pronto"]
    out = []
    if v:
        out.append(_a("rojo", "fa-building-columns", f"{len(v)} pagos de la empresa vencidos: {_s(sum(x['monto'] for x in v))}",
                      " · ".join(f"{x['titulo']} ({x['vence']:%d/%m})" for x in v[:3]), "/erp/finanzas", "Finanzas internas"))
    if p:
        out.append(_a("ambar", "fa-calendar-day", f"{len(p)} pagos vencen en los próximos 7 días: {_s(sum(x['monto'] for x in p))}",
                      " · ".join(f"{x['titulo']} ({x['vence']:%d/%m})" for x in p[:3]), "/erp/finanzas", "Finanzas internas"))
    return out


# ---------------------------------------------------------------- ventas
def _mes():
    hoy = date.today()
    ini = hoy.replace(day=1)
    fin = date(ini.year + (ini.month == 12), ini.month % 12 + 1, 1)
    pini = date(ini.year - (ini.month == 1), (ini.month - 2) % 12 + 1, 1)
    import calendar
    pdia = min(hoy.day, calendar.monthrange(pini.year, pini.month)[1])
    return hoy, ini, fin, pini, pini.replace(day=pdia) + timedelta(days=1)


def _ventas_de(ids, desde, hasta) -> tuple[int, float]:
    from . import metas
    cif = metas._cifras(desde, hasta)
    t = metas._suma(ids, cif) if ids is not None else metas._suma(list(cif), cif)
    return int(t["inst"]), float(t["monto"])


def _ritmo(hoy, ini, fin) -> float:
    return ((hoy - ini).days + 1) / (fin - ini).days


def _ventas_generales(op):
    from . import ventas_campo as vc
    if not (_libre(op) or _p(op, "crm/campo/admin")):
        return []
    from . import metas
    metas.tablas()
    G, out = "Ventas del mes", []
    hoy, ini, fin, pini, phasta = _mes()
    inst, monto = _ventas_de(None, ini, hoy + timedelta(days=1))
    pinst, pmonto = _ventas_de(None, pini, phasta)
    meta_m = metas._metas(f"{ini:%Y-%m}")
    gente = metas._gente()
    jefes = [i for i in gente if gente[i]["rol"] == "jefe_ventas"]
    meta = sum(meta_m.get(i, {}).get("meta", 0) for i in jefes)
    ritmo = _ritmo(hoy, ini, fin)
    if meta:
        av = inst / meta
        esperado = round(meta * ritmo)
        nivel = "verde" if av >= ritmo else ("ambar" if av >= ritmo * 0.8 else "rojo")
        out.append(_a(nivel, "fa-bullseye", f"Instaladas {inst} de {meta} de la meta ({round(av * 100)}%)",
                      f"A esta fecha deberían ir {esperado}" + (f": faltan {esperado - inst} para estar al día" if inst < esperado else ": van al día")
                      + f" · {_s(monto)} vendidos", "/erp/metas", G))
    else:
        out.append(_a("ambar", "fa-bullseye", "No hay meta de ventas para este mes", "Asígnala a los jefes de ventas en Metas y resultados", "/erp/metas", G))
    if pinst or inst:
        dif = inst - pinst
        out.append(_a("verde" if dif >= 0 else ("ambar" if inst >= pinst * 0.8 else "rojo"), "fa-chart-line",
                      f"{inst} instaladas vs {pinst} el mes pasado a la misma fecha ({'+' if dif >= 0 else ''}{dif})",
                      f"Monto: {_s(monto)} vs {_s(pmonto)}", "/erp/ventas", G))
    n = valor("SELECT COUNT(*) FROM iw_erp_ventas WHERE estado='prospecto' AND creado < DATE_SUB(NOW(), INTERVAL 1 DAY)")
    if n:
        out.append(_a("ambar", "fa-hourglass-half", f"{n} preventas esperan validación hace más de un día", "", "/erp/jefatura", G))
    _ = vc
    return out


def _mi_meta(op, me):
    """Jefe de ventas, supervisor o vendedor con ficha: su meta (o la de su organización) y su equipo."""
    if not me or me["rol"] not in ("jefe_ventas", "supervisor", "vendedor"):
        return []
    from . import metas
    from . import ventas_campo as vc
    metas.tablas()
    G, out = "Mi meta", []
    hoy, ini, fin, pini, phasta = _mes()
    pid = int(me["id"])
    rama = [i for i in vc.equipo_de(pid)] or [pid]
    m = metas._metas(f"{ini:%Y-%m}").get(pid)
    inst, monto = _ventas_de(rama, ini, hoy + timedelta(days=1))
    pinst, pmonto = _ventas_de(rama, pini, phasta)
    ritmo = _ritmo(hoy, ini, fin)
    quien = "Tu equipo" if me["rol"] != "vendedor" else "Tú"
    if m and (m["meta"] or m["monto"]):
        if m["meta"]:
            av = inst / m["meta"]
            faltan = max(m["meta"] - inst, 0)
            dias = max((fin - hoy).days, 1)
            nivel = "verde" if av >= ritmo or not faltan else ("ambar" if av >= ritmo * 0.8 else "rojo")
            out.append(_a(nivel, "fa-bullseye", f"Meta {metas.MESES[ini.month]}: {inst} de {m['meta']} instaladas ({round(av * 100)}%)",
                          (f"Faltan {faltan} en {dias} días: unas {faltan / dias:.1f} por día. " if faltan else "¡Meta cumplida! ")
                          + f"A esta fecha deberían ir {round(m['meta'] * ritmo)}.", "/erp/vendedor" if me["rol"] == "vendedor" else "/erp/metas", G))
        if m["monto"]:
            avm = monto / m["monto"]
            out.append(_a("verde" if avm >= ritmo else ("ambar" if avm >= ritmo * 0.8 else "rojo"), "fa-sack-dollar",
                          f"Meta en soles: {_s(monto)} de {_s(m['monto'])} ({round(avm * 100)}%)", "", "/erp/metas", G))
    else:
        out.append(_a("azul", "fa-bullseye", "Aún no tienes meta asignada este mes", f"{quien}: {inst} instaladas en lo que va del mes", "", G))
    dif = inst - pinst
    out.append(_a("verde" if dif >= 0 else "ambar", "fa-chart-line", f"{quien}: {inst} instaladas vs {pinst} el mes pasado a esta fecha",
                  f"{'+' if dif >= 0 else ''}{dif} · {_s(monto)} vs {_s(pmonto)}", "", G))
    if me["rol"] in ("jefe_ventas", "supervisor") and hoy.day >= 7:
        cif = metas._cifras(ini, hoy + timedelta(days=1))
        gente = metas._gente()
        ceros = [gente[i]["nombre"] for i in rama if i != pid and i in gente and gente[i]["rol"] == "vendedor" and not (cif.get(i) or {}).get("inst")]
        if ceros:
            out.append(_a("ambar", "fa-user-clock", f"{len(ceros)} vendedores sin instalaciones este mes",
                          ", ".join(n.title() for n in ceros[:6]) + ("…" if len(ceros) > 6 else ""), "/erp/supervisor" if me["rol"] == "supervisor" else "/erp/jefatura", G))
    if me["rol"] == "vendedor":
        n = valor("SELECT COUNT(*) FROM iw_erp_ventas WHERE vendedor_id=:p AND estado IN ('asignada','en_curso','reprogramada')", p=pid)
        b = valor("SELECT COUNT(*) FROM iw_erp_ventas WHERE vendedor_id=:p AND estado IN ('prospecto','preventa')", p=pid)
        if n or b:
            out.append(_a("azul", "fa-list-check", f"{n} ventas en agenda de instalación · {b} en bandeja", "Siguen su curso; revisa que tengan datos completos",
                          "/erp/vendedor", G))
    return out


def _zonas(op, me):
    if not me or me["rol"] not in ("supervisor", "jefe_ventas"):
        return []
    from . import rrhh
    G, out, hoy = "Zonas y rutas", [], date.today()
    uv = rrhh.ultimas_visitas()
    zs = filas("SELECT id, nombre FROM iw_rrhh_zonas WHERE activo=1")
    viejas = [(z["nombre"], (hoy - uv[int(z["id"])]["fecha"]).days if int(z["id"]) in uv else None) for z in zs]
    viejas = [x for x in viejas if x[1] is None or x[1] > 14]
    if viejas:
        viejas.sort(key=lambda x: -(x[1] if x[1] is not None else 9999))
        out.append(_a("ambar", "fa-map-location-dot", f"{len(viejas)} zonas sin visitar hace más de 14 días",
                      ", ".join(f"{n} ({'nunca' if d is None else str(d) + ' d'})" for n, d in viejas[:6]), "/erp/equipos/rutas", G))
    grupos = filas("SELECT id, nombre FROM iw_rrhh_grupos WHERE lider_id=:p", p=int(me["id"]))
    man = hoy + timedelta(days=1 if hoy.weekday() < 5 else 7 - hoy.weekday())
    sin = [g["nombre"] for g in grupos if not valor("SELECT COUNT(*) FROM iw_rrhh_rutas WHERE grupo_id=:g AND fecha=:f AND zonas<>''", g=g["id"], f=man)]
    if sin:
        out.append(_a("ambar", "fa-route", f"Sin ruta para el {man:%d/%m}: {', '.join(sin)}", "Arma la ruta para que el equipo sepa a qué zona ir",
                      "/erp/equipos/rutas", G))
    return out


# ---------------------------------------------------------------- coordinación
def _coordinador(op):
    if _libre(op) or not any(_p(op, "crm/campo/" + k) for k in ("asignar", "validar", "ordenes")):
        return []
    G, out = "Coordinación", []
    if _p(op, "crm/campo/validar"):
        n = valor("SELECT COUNT(*) FROM iw_erp_ventas WHERE estado='prospecto'")
        if n:
            out.append(_a("ambar", "fa-clipboard-check", f"{n} preventas por validar", "Pasan a tu bandeja para asignar técnico", "/erp/jefatura", G))
    if _p(op, "crm/campo/asignar"):
        x = fila("SELECT SUM(estado='preventa') pa, SUM(estado='reprogramada') re, SUM(estado IN ('asignada','reprogramada') AND fecha_prog < CURDATE()) atr "
                 "FROM iw_erp_ventas")
        if x and x["pa"]:
            out.append(_a("rojo" if int(x["pa"]) > 10 else "ambar", "fa-user-gear", f"{int(x['pa'])} instalaciones por asignar técnico", "", "/erp/jefatura", G))
        if x and x["atr"]:
            out.append(_a("rojo", "fa-calendar-xmark", f"{int(x['atr'])} instalaciones con fecha pasada sin cerrar", "Reprograma o confirma con el técnico", "/erp/jefatura", G))
    if _p(op, "crm/campo/ordenes"):
        o = fila("SELECT SUM(tipo<>'recojo') n, SUM(tipo='recojo') rec, SUM(prioridad='urgente') urg FROM iw_erp_ordenes WHERE estado='pendiente'")
        if o and o["n"]:
            out.append(_a("rojo" if o["urg"] else "ambar", "fa-screwdriver-wrench", f"{int(o['n'])} órdenes de trabajo por asignar",
                          f"{int(o['urg'])} urgentes" if o["urg"] else "", "/erp/ordenes", G))
        if o and o["rec"]:
            out.append(_a("ambar", "fa-box-open", f"{int(o['rec'])} recojos de equipos por asignar", "Clientes retirados o suspendidos hace tiempo",
                          "/erp/recojos?ver=abiertas", G))
        s_ = valor("SELECT COUNT(*) FROM iw_erp_solicitudes WHERE estado='pendiente'")
        if s_:
            out.append(_a("ambar", "fa-hand", f"{s_} solicitudes de técnicos sin responder", "", "/erp/solicitudes", G))
    if _p(op, "crm/campo/planta"):
        me = fila("SELECT id FROM iw_crm_personal WHERE operador_id=:o AND interno=0", o=int(op["id"]))
        if me:
            pl = valor("SELECT COUNT(*) FROM iw_erp_ordenes WHERE jefe_planta_id=:j AND estado='pendiente'", j=int(me["id"]))
            if pl:
                out.append(_a("ambar", "fa-tower-cell", f"{pl} trabajos de planta en tu bandeja sin asignar", "", "/erp/planta/bandeja", "Planta"))
    pr = fila("SELECT SUM(p.fechalimite=CURDATE()) hoy, SUM(p.fechalimite<CURDATE()) venc FROM iw_promesas p JOIN facturas f ON f.id=p.idfactura "
              "WHERE p.estado='activa' AND f.estado='No pagado'")
    if pr and pr["hoy"]:
        out.append(_a("ambar", "fa-handshake", f"Cobros por hacer: {int(pr['hoy'])} promesas de pago vencen hoy", "Llama antes de que el corte los vuelva a suspender",
                      "", "Cobros"))
    if pr and pr["venc"]:
        out.append(_a("rojo", "fa-handshake-slash", f"{int(pr['venc'])} promesas de pago vencidas sin pagar", "", "", "Cobros"))
    if not out:
        out.append(_a("verde", "fa-circle-check", "Tu bandeja está al día", "Sin preventas por validar, instalaciones u órdenes por asignar", "", G))
    return out


# ---------------------------------------------------------------- almacén y carros
def _almacen(op):
    if not (_libre(op) or _p(op, "almacen/productos/menu")):
        return []
    from . import kardex
    if not kardex.listo():
        return []
    G, out = "Almacén", []
    st = kardex.stock_total()
    pr = kardex._prods()
    bajo = [(p["producto"], st.get(i, 0), float(p["stock_min"] or 0)) for i, p in pr.items()
            if int(p["activo"] or 0) and float(p["stock_min"] or 0) > 0 and st.get(i, 0) <= float(p["stock_min"] or 0)]
    agot = [b for b in bajo if b[1] <= 0]
    if agot:
        out.append(_a("rojo", "fa-box-open", f"{len(agot)} productos agotados", ", ".join(b[0] for b in agot[:6]), "/almacen/kardex", G))
    resto = [b for b in bajo if b[1] > 0]
    if resto:
        out.append(_a("ambar", "fa-boxes-stacked", f"{len(resto)} productos en el mínimo o por debajo",
                      ", ".join(f"{b[0]} ({b[1]:g} de mín. {b[2]:g})" for b in resto[:5]), "/almacen/kardex", G))
    n = valor("SELECT COUNT(*) FROM iw_alm_movs WHERE estado='por_recibir' AND creado < DATE_SUB(NOW(), INTERVAL 1 DAY)")
    if n:
        out.append(_a("ambar", "fa-people-carry-box", f"{n} entregas a técnicos sin «Recibí» hace más de un día", "", "/almacen/kardex/movimientos?estado=por_recibir", G))
    try:
        rv = valor("SELECT COUNT(DISTINCT o.id) FROM iw_erp_ordenes o JOIN iw_recojo_items i ON i.orden_id=o.id WHERE o.tipo='recojo' "
                   "AND o.estado='cerrada' AND i.estado IN ('recogido','danado') AND i.validado IS NULL")
    except Exception:  # noqa: BLE001
        rv = 0
    if rv:
        out.append(_a("ambar", "fa-truck-ramp-box", f"{rv} recojos de equipos por validar", "El técnico ya los trajo: valida para que entren al stock", "/erp/recojos", G))
    return out


def _carros(op):
    if not (_libre(op) or _p(op, "modulos/carros/dashboard_view")):
        return []
    G, out = "Carros", []
    docs = filas("SELECT v.placa, d.tipo, MAX(d.vence) vence FROM iw_car_documentos d JOIN iw_car_vehiculos v ON v.id=d.vehiculo_id "
                 "GROUP BY d.vehiculo_id, d.tipo HAVING vence <= DATE_ADD(CURDATE(), INTERVAL 30 DAY) ORDER BY vence")
    hoy = date.today()
    venc = [d for d in docs if d["vence"] < hoy]
    prox = [d for d in docs if d["vence"] >= hoy]
    if venc:
        out.append(_a("rojo", "fa-file-circle-exclamation", f"{len(venc)} documentos de carros vencidos",
                      ", ".join(f"{d['placa']} {d['tipo']} ({d['vence']:%d/%m})" for d in venc[:5]), "/carros", G))
    if prox:
        out.append(_a("ambar", "fa-car", f"{len(prox)} documentos de carros vencen en 30 días",
                      ", ".join(f"{d['placa']} {d['tipo']} ({d['vence']:%d/%m})" for d in prox[:5]), "/carros", G))
    m = filas("SELECT v.placa, m.titulo, m.estimado FROM iw_car_mantenimientos m JOIN iw_car_vehiculos v ON v.id=m.vehiculo_id "
              "WHERE m.estado='Pendiente' AND m.eliminado IS NULL AND m.estimado <= DATE_ADD(CURDATE(), INTERVAL 7 DAY) ORDER BY m.estimado")
    if m:
        out.append(_a("rojo" if any(x["estimado"] < hoy for x in m) else "ambar", "fa-screwdriver-wrench", f"{len(m)} mantenimientos atrasados o de esta semana",
                      ", ".join(f"{x['placa']}: {x['titulo']} ({x['estimado']:%d/%m})" for x in m[:4]), "/carros", G))
    return out


def _corporativo(op):
    """Documentos corporativos vencidos, por vencer (90 días) y por firmar (corporativo.py)."""
    from . import corporativo
    return [_a(n, i, t, det, u, "Corporativo") for n, i, t, det, u in corporativo.alertas(op)]


# ---------------------------------------------------------------- técnico
def _tecnico(op, me):
    if not _p(op, "crm/campo/tecnico") or _libre(op) or _p(op, "crm/campo/admin"):
        return []
    G, out, lid = "Mi trabajo", [], int(op["id"])
    from . import kardex
    pid = int(me["id"]) if me else 0
    if pid:
        o = fila("SELECT COUNT(*) n, SUM(prioridad='urgente') urg, SUM(tipo='recojo') rec, SUM(estado='en_curso') cur FROM iw_erp_ordenes "
                 "WHERE tecnico_id=:p AND estado IN ('asignada','en_curso')", p=pid)
        if o and o["n"]:
            out.append(_a("rojo" if o["urg"] else "azul", "fa-screwdriver-wrench", f"Tienes {o['n']} órdenes de trabajo abiertas",
                          (f"{int(o['urg'])} urgentes · " if o["urg"] else "") + (f"{int(o['rec'])} recojos de equipos · " if o["rec"] else "")
                          + (f"{int(o['cur'])} en curso" if o["cur"] else "sin iniciar"), "/erp/tecnico", G))
    v = valor("SELECT COUNT(*) FROM iw_erp_ventas WHERE tecnico_id=:l AND estado IN ('asignada','en_curso','reprogramada')", l=lid)
    if v:
        out.append(_a("azul", "fa-house-signal", f"{v} instalaciones asignadas", "Revisa tu agenda y registra los materiales usados en cada una", "/erp/tecnico", G))
    n = kardex.pendientes_login(lid)
    if n:
        out.append(_a("ambar", "fa-people-carry-box", f"El almacén te entregó material: {n} entrega{'s' if n != 1 else ''} por confirmar",
                      "Revisa y pulsa «Recibí todo»", "/almacen/mi-stock", G))
    if kardex.listo():
        st = filas("SELECT p.producto, SUM(k.entrada-k.salida) n FROM iw_alm_kardex k JOIN iw_almacenes a ON a.id=k.almacen_id "
                   "JOIN iw_crm_personal pe ON pe.id=a.responsable_id JOIN productos p ON p.id=k.producto_id WHERE a.tipo='movil' AND pe.operador_id=:o "
                   "GROUP BY k.producto_id HAVING n>0", o=lid)
        if st:
            out.append(_a("azul", "fa-truck-pickup", f"En tu móvil: {len(st)} productos", ", ".join(f"{x['producto']} {float(x['n']):g}" for x in st[:6]),
                          "/almacen/mi-stock", G))
    if not out:
        out.append(_a("verde", "fa-circle-check", "No tienes trabajos pendientes", "Cuando te asignen una instalación u orden aparecerá aquí", "/erp/tecnico", G))
    return out


# ---------------------------------------------------------------- armado
ORDEN = {"rojo": 0, "ambar": 1, "azul": 2, "verde": 3}


def calcular(op) -> list[dict]:
    if not op:
        return []
    me = fila("SELECT id, nombre, rol FROM iw_crm_personal WHERE operador_id=:o AND interno=0 AND activo=1", o=int(op["id"]))
    rol = (me["rol"] if me else "") or ("admin_erp" if _libre(op) else "")
    cfg = {k: v for (k, r_), v in config().items() if r_ == rol} if rol else {}
    out = []
    for f, args in ((_tecnico, (op, me)), (_mi_meta, (op, me)), (_nuevos, (op, me)), (_equipos, (op, me)), (_zonas, (op, me)), (_ventas_generales, (op,)), (_coordinador, (op,)), (_cobranza, (op,)), (_facturacion_auto, (op,)),
                    (_caja, (op,)), (_almacen, (op,)), (_carros, (op,)), (_corporativo, (op,))):
        out += [x for x in _seguro(f, *args) if cfg.get(x["t"], True)]
    # alertas asignadas a mano a este rol aunque sus permisos no las den
    extra = {k for k, v in cfg.items() if v} - {x["t"] for x in out}
    if extra:
        tk = _FORZAR.set(True)
        try:
            for f in (_ventas_generales, _coordinador, _cobranza, _caja, _almacen, _carros):
                out += [x for x in _seguro(f, op) if x["t"] in extra]
            out += [x for x in _seguro(_nuevos, op, me) if x["t"] in extra]
            out += [x for x in _seguro(_equipos, op, me) if x["t"] in extra]
        finally:
            _FORZAR.reset(tk)
    return out


_CFG: list = [0.0, {}]


def config() -> dict:
    """Ajustes de Alertas por rol: {(tipo, rol): True/False} solo donde difiere de lo que dan los permisos."""
    if time.time() - _CFG[0] < 60:
        return _CFG[1]
    tablas()
    _CFG[1] = {(x["tipo"], x["rol"]): bool(x["activo"]) for x in filas("SELECT tipo, rol, activo FROM iw_alertas_roles")}
    _CFG[0] = time.time()
    return _CFG[1]


def _nuevos(op, me):
    """Clientes instalados en los 3 meses anteriores que nunca pagaron o dejaron de pagar (Julio 18/12)."""
    rol = (me["rol"] if me else "") or ("admin_erp" if _libre(op) else "")
    if not _FORZAR.get() and rol not in ("admin_erp", "vendedor", "supervisor", "jefe_ventas", "coordinador") and not _libre(op) \
            and not (not rol and (_p(op, "crm/reportes/menu") or _p(op, "crm/campo/validar"))):
        return []
    from . import reportes
    alc = None if _FORZAR.get() else reportes.alcance_ventas(op)
    xs = reportes.nuevos_sin_pagar(alc, solo_problema=True)
    if not xs:
        return []
    nun = [x for x in xs if x["situacion"] == "Nunca pagó"]
    dej = [x for x in xs if x["situacion"] == "Dejó de pagar"]
    ini, fin = reportes.ventana_nuevos()
    quien = "Clientes" if alc is None else ("Tus clientes" if len(alc) == 1 else "Clientes de tu equipo")
    deuda = sum(float(x["deuda"] or 0) for x in xs)
    return [_a("rojo" if nun else "ambar", "fa-user-plus", f"{quien} nuevos sin pagar: {len(nun)} nunca pagaron · {len(dej)} dejaron de pagar",
               f"Instalados de {reportes.MESES_TXT[ini.month]} a {reportes.MESES_TXT[(fin - timedelta(days=1)).month]} · deben {_s(deuda)} · "
               + ", ".join((x["nombre"] or "").title() for x in xs[:4]) + ("…" if len(xs) > 4 else ""), "/erp/seguimiento", "Clientes nuevos")]


def _clave(x) -> str:
    import re
    return (x["grupo"] + ":" + re.sub(r"[\d.,]+|S/", "#", x["titulo"]))[:150]


@una_vez
def tablas():
    from sqlalchemy import text
    from .db import engine
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_alertas_log (id INT AUTO_INCREMENT PRIMARY KEY, login_id INT NOT NULL, fecha DATETIME NOT NULL, "
                       "accion VARCHAR(10) NOT NULL, clave VARCHAR(150) NOT NULL DEFAULT '', nivel VARCHAR(6) NOT NULL DEFAULT '', titulo VARCHAR(255) NOT NULL DEFAULT '', "
                       "ip VARCHAR(45) NOT NULL DEFAULT '', KEY k_l (login_id, fecha), KEY k_f (fecha)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_alertas_roles (tipo VARCHAR(30) NOT NULL, rol VARCHAR(30) NOT NULL, activo TINYINT NOT NULL, "
                       "por INT NOT NULL DEFAULT 0, fecha DATETIME NULL, PRIMARY KEY (tipo, rol)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_alertas_vistas (login_id INT NOT NULL, clave VARCHAR(150) NOT NULL, accion VARCHAR(8) NOT NULL, "
                       "nivel VARCHAR(6) NOT NULL DEFAULT '', fecha DATE NOT NULL, PRIMARY KEY (login_id, clave, accion)) DEFAULT CHARSET=utf8mb4"))


def _marcar(items: list, lid: int) -> list:
    """cerrada = ya no sale como aviso emergente hoy; quitada = no sale en la campana mientras siga en el mismo nivel."""
    tablas()
    vs = {(x["clave"], x["accion"]): x for x in filas("SELECT clave, accion, nivel, fecha FROM iw_alertas_vistas WHERE login_id=:l", l=lid)}
    hoy = date.today()
    for x in items:
        x["clave"] = _clave(x)
        c = vs.get((x["clave"], "cerrada"))
        q = vs.get((x["clave"], "quitada"))
        # en cada ingreso salen todas las alertas que no quitó (cerrarlas solo vale para esa sesión)
        x["popup"] = not (q and q["nivel"] == x["nivel"])
        x["quitada"] = bool(q and q["nivel"] == x["nivel"])
    return items


def de(op, fresco: bool = False) -> list[dict]:
    if not op:
        return []
    k = int(op["id"])
    c = _CACHE.get(k)
    if fresco or not c or time.time() - c[0] > TTL:
        v = calcular(op)
        _CACHE[k] = (time.time(), v)
        return _marcar([dict(x) for x in v], k)
    return _marcar([dict(x) for x in c[1]], k)


def conteo(op) -> int | None:
    """Para el ícono de arriba: alertas rojas y ámbar. Si el dato está viejo se recalcula en segundo plano."""
    if not op:
        return None
    k = int(op["id"])
    c = _CACHE.get(k)
    if (not c or time.time() - c[0] > TTL) and k not in _CALC:
        _CALC.add(k)

        def run():
            try:
                _CACHE[k] = (time.time(), calcular(op))
            finally:
                _CALC.discard(k)
        threading.Thread(target=run, daemon=True).start()
    if not c:
        return None
    return sum(1 for x in _marcar([dict(x) for x in c[1]], k) if x["nivel"] in ("rojo", "ambar") and not x["quitada"])


@r.get("/erp/alertas.json")
def json_(request: Request):
    op = getattr(request.state, "op", None)
    items = [dict(x, popup=True) for x in de(op) if not x["quitada"]]
    items.sort(key=lambda x: ORDEN.get(x["nivel"], 9))
    import hashlib
    ses = hashlib.sha1((request.cookies.get("iw_sesion") or "").encode()).hexdigest()[:12]
    return {"items": items, "n": sum(1 for x in items if x["nivel"] in ("rojo", "ambar")), "sesion": ses}


@r.post("/erp/alertas/{accion}")
async def accion(request: Request, accion: str):
    from sqlalchemy import text
    from .db import engine
    op = getattr(request.state, "op", None)
    f = await request.form()
    if not op or accion not in ("cerrar", "quitar", "restaurar", "abrir"):
        return {"ok": False}
    tablas()
    cl = str(f.get("clave") or "")[:150]
    _log(request, op, accion, cl, str(f.get("nivel") or ""), str(f.get("titulo") or ""))
    if accion == "abrir":
        return {"ok": True}
    with engine.begin() as c:
        if accion == "restaurar":
            c.execute(text("DELETE FROM iw_alertas_vistas WHERE login_id=:l AND clave=:c"), {"l": int(op["id"]), "c": cl})
        else:
            c.execute(text("INSERT INTO iw_alertas_vistas (login_id, clave, accion, nivel, fecha) VALUES (:l,:c,:a,:n,CURDATE()) "
                           "ON DUPLICATE KEY UPDATE nivel=:n, fecha=CURDATE()"),
                      {"l": int(op["id"]), "c": cl, "a": "cerrada" if accion == "cerrar" else "quitada", "n": str(f.get("nivel") or "")[:6]})
    return {"ok": True}


ACCIONES = {"mostrada": "Se le mostró al ingresar", "cerrar": "Cerró el aviso", "quitar": "La quitó de la campana", "restaurar": "La volvió a mostrar",
            "abrir": "Abrió la alerta"}


def _log(request, op, accion, clave, nivel, titulo):
    from sqlalchemy import text
    from .db import engine
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "") or "").split(",")[0].strip()[:45]
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_alertas_log (login_id, fecha, accion, clave, nivel, titulo, ip) VALUES (:l, NOW(), :a, :c, :n, :t, :ip)"),
                  {"l": int(op["id"]), "a": accion, "c": clave[:150], "n": nivel[:6], "t": " ".join(titulo.split())[:255], "ip": ip})


@r.post("/erp/alertas/log/mostradas")
async def mostradas(request: Request):
    import json
    op = getattr(request.state, "op", None)
    f = await request.form()
    if not op:
        return {"ok": False}
    tablas()
    try:
        xs = json.loads(str(f.get("claves") or "[]"))[:40]
    except ValueError:
        xs = []
    for x in xs:
        if isinstance(x, list) and len(x) == 3:
            _log(request, op, "mostrada", str(x[0]), str(x[1]), str(x[2]))
    return {"ok": True}


@r.get("/erp/alertas/registro")
def registro(request: Request, usuario: int = 0, desde: str = "", hasta: str = "", accion: str = ""):
    op = getattr(request.state, "op", None)
    tablas()
    hoy = date.today()
    d1 = desde or (hoy - timedelta(days=7)).isoformat()
    d2 = hasta or hoy.isoformat()
    cond, p = ["g.fecha>=:d1", "g.fecha<DATE_ADD(:d2, INTERVAL 1 DAY)"], {"d1": d1, "d2": d2}
    if usuario:
        cond.append("g.login_id=:u")
        p["u"] = usuario
    if accion in ACCIONES:
        cond.append("g.accion=:a")
        p["a"] = accion
    filas_ = filas("SELECT g.*, l.nombre, l.username usuario FROM iw_alertas_log g LEFT JOIN login l ON l.id=g.login_id WHERE " + " AND ".join(cond) +
                   " ORDER BY g.id DESC LIMIT 2000", **p)
    usuarios = filas("SELECT DISTINCT g.login_id id, l.nombre FROM iw_alertas_log g LEFT JOIN login l ON l.id=g.login_id ORDER BY l.nombre")
    from .main import pagina
    _ = op
    return pagina(request, "alertas_registro.html", titulo="Registro de alertas", filas=filas_, usuarios=usuarios, usuario=usuario, d1=d1, d2=d2,
                  accion=accion, acciones=ACCIONES)


ROLES_TXT = {"admin_erp": "Administrador", "jefe_ventas": "Jefe de ventas", "supervisor": "Supervisor", "vendedor": "Vendedor", "coordinador": "Coordinador",
             "jefe_planta": "Jefe de planta", "tecnico": "Técnico", "almacenero": "Almacén", "": "Sin ficha ERP"}


@r.get("/erp/alertas")
def pantalla(request: Request, usuario: int = 0):
    from . import acceso
    op = getattr(request.state, "op", None)
    jefe = bool(op) and (acceso.es_libre(op) or acceso.puede_permiso(op, "crm/reportes/menu"))
    usuarios, viendo = [], None
    if jefe:
        usuarios = [dict(x) for x in filas("SELECT l.id, l.nombre, COALESCE(p.rol,'') rol FROM login l LEFT JOIN iw_crm_personal p ON p.operador_id=l.id AND p.interno=0 "
                                           "WHERE l.estado='activo' OR p.activo=1 GROUP BY l.id ORDER BY FIELD(COALESCE(p.rol,''),'admin_erp','jefe_ventas','supervisor','vendedor','coordinador','jefe_planta','tecnico','almacenero',''), l.nombre")]
        if usuario and usuario != int(op["id"]):
            viendo = next((u for u in usuarios if int(u["id"]) == usuario), None)
    if viendo:
        items = [dict(x, quitada=False) for x in calcular({"id": int(viendo["id"]), "nombre": viendo["nombre"]})]
    else:
        items = de(op, fresco=time.time() - _CACHE.get(int(op["id"]), (0.0,))[0] > 30)  # recién calculadas: no se repite
    items.sort(key=lambda x: ORDEN.get(x["nivel"], 9))
    grupos: dict[str, list] = {}
    for x in sorted(items, key=lambda x: ORDEN.get(x["nivel"], 9)):
        grupos.setdefault(x["grupo"] or "General", []).append(x)
    from .main import pagina
    return pagina(request, "alertas.html", titulo="Alertas de " + viendo["nombre"] if viendo else "Mis alertas", grupos=grupos, usuarios=usuarios,
                  viendo=viendo, usuario=usuario, roles=ROLES_TXT, n_rojo=sum(1 for x in items if x["nivel"] == "rojo"),
                  n_ambar=sum(1 for x in items if x["nivel"] == "ambar"), total=len(items))


# Catálogo de alertas (Julio 18/12): tipo, grupo, nombre, colores, regla por defecto, personal, (grupo, ícono) que la generan.
# regla = ("rol", [roles]) o ("perm", [permisos: basta uno]). personal=True: depende de la persona (su meta, su agenda): solo se puede quitar.
CATALOGO = [
    ("nue_pago", "Clientes nuevos", "Clientes instalados en los 3 meses anteriores que nunca pagaron o dejaron de pagar (el vendedor ve los suyos, supervisor y jefe su equipo)",
     "rojo si alguno nunca pagó, ámbar", ("rol", ["admin_erp", "vendedor", "supervisor", "jefe_ventas", "coordinador"]), False, [("Clientes nuevos", "fa-user-plus")]),
    ("rec_eq", "Equipos por recoger", "Clientes retirados o con más de 3 meses suspendidos que deben devolver su equipo (hasta marcar Recogido / No lo entregó)",
     "rojo", ("rol", ["admin_erp", "jefe_ventas", "coordinador"]), False, [("Equipos por recoger", "fa-box-archive")]),
    ("cob_recup", "Cobranza", "Por cobrar recuperable (activos con deuda y suspendidos de menos de 3 meses)", "ámbar", ("perm", ["crm/reportes/menu"]), False, [("Cobranza", "fa-file-invoice-dollar")]),
    ("cob_corte", "Cobranza", "Clientes del corte de este mes que siguen sin pagar", "rojo si >50 suspendidos, ámbar", ("perm", ["crm/reportes/menu"]), False, [("Cobranza", "fa-user-slash")]),
    ("caja_venc", "Pagos de la empresa", "Pagos vencidos (préstamos, proveedores, pagos fijos)", "rojo", ("perm", ["crm/tesoreria/menu"]), False, [("Finanzas internas", "fa-building-columns")]),
    ("caja_prox", "Pagos de la empresa", "Pagos que vencen en los próximos 7 días", "ámbar", ("perm", ["crm/tesoreria/menu"]), False, [("Finanzas internas", "fa-calendar-day")]),
    ("ven_meta", "Ventas del mes", "Meta general vs ritmo del mes, o «No hay meta»", "verde · ámbar · rojo", ("perm", ["crm/campo/admin"]), False, [("Ventas del mes", "fa-bullseye")]),
    ("ven_mes", "Ventas del mes", "Instaladas vs el mes pasado a la misma fecha (empresa)", "verde · ámbar · rojo", ("perm", ["crm/campo/admin"]), False, [("Ventas del mes", "fa-chart-line")]),
    ("ven_prev", "Ventas del mes", "Preventas que esperan validación más de un día", "ámbar", ("perm", ["crm/campo/admin"]), False, [("Ventas del mes", "fa-hourglass-half")]),
    ("mm_meta", "Mi meta", "Su meta de instalaciones: avance, faltan, cuántas por día", "azul · verde · ámbar · rojo", ("rol", ["jefe_ventas", "supervisor", "vendedor"]), True, [("Mi meta", "fa-bullseye")]),
    ("mm_soles", "Mi meta", "Su meta en soles", "verde · ámbar · rojo", ("rol", ["jefe_ventas", "supervisor", "vendedor"]), True, [("Mi meta", "fa-sack-dollar")]),
    ("mm_mes", "Mi meta", "Instaladas vs el mes pasado a la misma fecha (suyas o de su equipo)", "verde · ámbar", ("rol", ["jefe_ventas", "supervisor", "vendedor"]), True, [("Mi meta", "fa-chart-line")]),
    ("mm_ceros", "Mi meta", "Vendedores de su equipo sin instalaciones (desde el día 7)", "ámbar", ("rol", ["jefe_ventas", "supervisor"]), True, [("Mi meta", "fa-user-clock")]),
    ("mm_curso", "Mi meta", "Sus ventas en agenda de instalación y en bandeja", "azul", ("rol", ["vendedor"]), True, [("Mi meta", "fa-list-check")]),
    ("zon_vis", "Zonas y rutas", "Zonas sin visitar hace más de 14 días", "ámbar", ("rol", ["jefe_ventas", "supervisor"]), True, [("Zonas y rutas", "fa-map-location-dot")]),
    ("zon_ruta", "Zonas y rutas", "Equipos sin ruta para el siguiente día hábil", "ámbar", ("rol", ["jefe_ventas", "supervisor"]), True, [("Zonas y rutas", "fa-route")]),
    ("co_val", "Coordinación", "Preventas por validar", "ámbar", ("perm", ["crm/campo/validar"]), False, [("Coordinación", "fa-clipboard-check")]),
    ("co_asig", "Coordinación", "Instalaciones por asignar técnico / con fecha pasada", "ámbar · rojo", ("perm", ["crm/campo/asignar"]), False, [("Coordinación", "fa-user-gear"), ("Coordinación", "fa-calendar-xmark")]),
    ("co_ord", "Coordinación", "Órdenes de trabajo por asignar (rojo si hay urgentes)", "ámbar · rojo", ("perm", ["crm/campo/ordenes"]), False, [("Coordinación", "fa-screwdriver-wrench")]),
    ("co_rec", "Coordinación", "Recojos de equipos por asignar", "ámbar", ("perm", ["crm/campo/ordenes"]), False, [("Coordinación", "fa-box-open")]),
    ("co_sol", "Coordinación", "Solicitudes de técnicos sin responder", "ámbar", ("perm", ["crm/campo/ordenes"]), False, [("Coordinación", "fa-hand")]),
    ("co_prom", "Coordinación", "Promesas de pago que vencen hoy / vencidas", "ámbar · rojo", ("perm", ["crm/campo/validar", "crm/campo/asignar", "crm/campo/ordenes"]), False, [("Cobros", "fa-handshake"), ("Cobros", "fa-handshake-slash")]),
    ("co_ok", "Coordinación", "«Tu bandeja está al día»", "verde", ("perm", ["crm/campo/validar", "crm/campo/asignar", "crm/campo/ordenes"]), False, [("Coordinación", "fa-circle-check")]),
    ("pla_band", "Planta", "Trabajos de planta en su bandeja sin asignar", "ámbar", ("perm", ["crm/campo/planta"]), True, [("Planta", "fa-tower-cell")]),
    ("alm_agot", "Almacén", "Productos agotados", "rojo", ("perm", ["almacen/productos/menu"]), False, [("Almacén", "fa-box-open")]),
    ("alm_min", "Almacén", "Productos en el mínimo o por debajo", "ámbar", ("perm", ["almacen/productos/menu"]), False, [("Almacén", "fa-boxes-stacked")]),
    ("alm_ent", "Almacén", "Entregas a técnicos sin «Recibí» hace más de un día", "ámbar", ("perm", ["almacen/productos/menu"]), False, [("Almacén", "fa-people-carry-box")]),
    ("alm_rec", "Almacén", "Recojos de equipos por validar", "ámbar", ("perm", ["almacen/productos/menu"]), False, [("Almacén", "fa-truck-ramp-box")]),
    ("car_doc", "Carros", "Documentos (SOAT, revisión) vencidos o por vencer en 30 días", "rojo · ámbar", ("perm", ["modulos/carros/dashboard_view"]), False, [("Carros", "fa-file-circle-exclamation"), ("Carros", "fa-car")]),
    ("car_mant", "Carros", "Mantenimientos atrasados o de esta semana", "rojo · ámbar", ("perm", ["modulos/carros/dashboard_view"]), False, [("Carros", "fa-screwdriver-wrench")]),
    ("tec_ord", "Mi trabajo (técnico)", "Órdenes de trabajo abiertas (rojo si hay urgentes)", "azul · rojo", ("perm", ["crm/campo/tecnico"]), True, [("Mi trabajo", "fa-screwdriver-wrench")]),
    ("tec_inst", "Mi trabajo (técnico)", "Instalaciones asignadas", "azul", ("perm", ["crm/campo/tecnico"]), True, [("Mi trabajo", "fa-house-signal")]),
    ("tec_ent", "Mi trabajo (técnico)", "Material entregado por confirmar («Recibí»)", "ámbar", ("perm", ["crm/campo/tecnico"]), True, [("Mi trabajo", "fa-people-carry-box")]),
    ("tec_movil", "Mi trabajo (técnico)", "Productos en su móvil", "azul", ("perm", ["crm/campo/tecnico"]), True, [("Mi trabajo", "fa-truck-pickup")]),
    ("tec_ok", "Mi trabajo (técnico)", "«No tienes trabajos pendientes»", "verde", ("perm", ["crm/campo/tecnico"]), True, [("Mi trabajo", "fa-circle-check")]),
]
TIPO_DE = {gi: c[0] for c in CATALOGO for gi in c[6]}


def _por_defecto(c, rol: str) -> bool:
    from . import accesos
    tipo, vals = c[4]
    perf = accesos.PERFILES.get(rol, [])
    if c[1].startswith("Mi trabajo") and "crm/campo/admin" in perf:
        return False
    return (rol in vals) if tipo == "rol" else any(v in perf for v in vals)


def _matriz():
    from . import accesos
    roles = list(accesos.TIPOS_ERP)
    cfg = config()
    out = []
    for c in CATALOGO:
        tipo, vals = c[4]
        quien = ("Rol: " + ", ".join(dict(accesos.TIPOS_ERP).get(v, v).replace(" ERP", "") for v in vals)) if tipo == "rol" else \
            "Permiso: " + " o ".join(accesos.ETIQUETAS.get(v, {"crm/reportes/menu": "Reportes", "crm/tesoreria/menu": "Finanzas internas"}.get(v, v)) for v in vals)
        celdas = {}
        for k, _ in roles:
            d = _por_defecto(c, k)
            v = cfg.get((c[0], k), d)
            celdas[k] = {"on": v, "def": d, "cambiado": v != d, "bloq": c[5] and not d}
        out.append({"tipo": c[0], "grupo": c[1], "nombre": c[2], "colores": c[3], "quien": quien, "personal": c[5], "celdas": celdas})
    return roles, out


@r.get("/erp/alertas/roles")
def por_rol(request: Request, ok: str = ""):
    roles, filas_ = _matriz()
    gente = {}
    for u in filas("SELECT l.id, l.nombre, p.rol FROM login l JOIN iw_crm_personal p ON p.operador_id=l.id AND p.interno=0 AND p.activo=1 ORDER BY l.nombre"):
        gente.setdefault(u["rol"], []).append(u)
    from .main import pagina
    return pagina(request, "alertas_roles.html", titulo="Alertas por rol", roles=roles, filas=filas_, gente=gente, ok=ok,
                  cambios=sum(1 for f in filas_ for c in f["celdas"].values() if c["cambiado"]))


@r.post("/erp/alertas/roles/guardar")
async def por_rol_guardar(request: Request):
    from fastapi.responses import RedirectResponse
    from sqlalchemy import text
    from .db import engine
    op = getattr(request.state, "op", None)
    f = await request.form()
    roles, filas_ = _matriz()
    restablecer = f.get("restablecer") == "1"
    n = 0
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_alertas_roles"))
        if not restablecer:
            for fi in filas_:
                for k, _ in roles:
                    ce = fi["celdas"][k]
                    v = f.get(f"{fi['tipo']}__{k}") == "1"
                    if ce["bloq"]:
                        v = False
                    if v != ce["def"]:
                        c.execute(text("INSERT INTO iw_alertas_roles (tipo, rol, activo, por, fecha) VALUES (:t, :r, :a, :p, NOW())"),
                                  {"t": fi["tipo"], "r": k, "a": int(v), "p": int(op["id"]) if op else 0})
                        n += 1
    _CFG[0] = 0
    _CACHE.clear()
    return RedirectResponse("/erp/alertas/roles?ok=" + ("restablecido" if restablecer else "guardado"), status_code=303)
