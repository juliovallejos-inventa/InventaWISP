"""Ciclo de facturación y corte, en SIMULACIÓN (no escribe ni toca los MikroTik).

Reglas tomadas de la configuración real de MikroWISP (tblavisouser por cliente):
- Postpago, día de pago `diapago`; la factura se crea `diafactura` días antes.
- Monto = suma de `tblservicios.costo` del cliente; un ítem por servicio con su descripción.
- Solo clientes ACTIVO ("Facturar suspendidos" está desactivado).
- Corte: facturas sin pagar vencidas hace más de `corteautomatico` días (días de gracia) y
  al menos `meses` facturas vencidas.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from .db import fila, filas, valor


def _proximo_pago(fecha: date, dia: int) -> date:
    dia = max(1, min(int(dia or 1), 28))
    p = fecha.replace(day=dia)
    if p <= fecha:
        p = (p.replace(day=1) + timedelta(days=32)).replace(day=dia)
    return p


_EVS = {}


def _eventos(cid: int):
    """Eventos Suspendido/Activado del cliente; se cargan todos de una vez por cada cálculo del ciclo."""
    if "por" not in _EVS:
        por = defaultdict(list)
        for e in filas("SELECT idcliente c, DATE(fechalog) f, IF(log LIKE 'Servicio Suspendido%%', 0, 1) activo, "
                       "(log LIKE 'Nuevo cliente registrado%%' OR log LIKE 'Cliente reactivado%%') alta FROM logsistema "
                       "WHERE (log LIKE 'Servicio Suspendido%%' OR log LIKE 'Servicio Activado%%' OR log LIKE 'Nuevo cliente registrado%%' "
                       "OR log LIKE 'Cliente reactivado%%') AND idcliente>0 ORDER BY fechalog, id"):
            if e["alta"]:  # el que volvió sobre su misma ficha empieza de cero: el corte de su período anterior no le descuenta días (Julio 22/12)
                por[int(e["c"])].clear()
            else:
                por[int(e["c"])].append(e)
        _EVS["por"] = por
    return _EVS["por"].get(int(cid), [])


def dias_activos(cid: int, ini: date, fin: date) -> int:
    """Días del periodo [ini, fin] en que el servicio estuvo activo, según los logs «Servicio Suspendido» / «Servicio Activado»
    (los escriben MikroWISP e Inventa ISP). Pedido de Julio 2026-12-02: si el cliente se reactiva a mitad de mes
    (p. ej. paga el 07/11 tras un corte del 04/10), la factura del mes cobra solo del 07 al fin de mes."""
    evs = [e for e in _eventos(cid) if e["f"] <= fin]
    activo = True
    for e in evs:  # estado al empezar el periodo
        if e["f"] < ini:
            activo = bool(e["activo"])
    dias, d = 0, ini
    por_dia = defaultdict(list)
    for e in evs:
        if ini <= e["f"] <= fin:
            por_dia[e["f"]].append(bool(e["activo"]))
    while d <= fin:
        # el día del corte y el día de la reconexión cuentan como consumidos (corte el 04 -> se cobra del 1 al 4)
        usado = activo or any(por_dia.get(d, []))
        if d in por_dia:
            activo = por_dia[d][-1]
        dias += 1 if usado else 0
        d += timedelta(days=1)
    return dias


def rangos_activos(cid: int, ini: date, fin: date) -> list[tuple[date, date]]:
    """Tramos de días consumidos dentro de [ini, fin] (mismo criterio que dias_activos)."""
    evs = [e for e in _eventos(cid) if e["f"] <= fin]
    activo = True
    for e in evs:
        if e["f"] < ini:
            activo = bool(e["activo"])
    por_dia = defaultdict(list)
    for e in evs:
        if ini <= e["f"] <= fin:
            por_dia[e["f"]].append(bool(e["activo"]))
    out, d, desde = [], ini, None
    while d <= fin:
        usado = activo or any(por_dia.get(d, []))
        if d in por_dia:
            activo = por_dia[d][-1]
        if usado and desde is None:
            desde = d
        if not usado and desde is not None:
            out.append((desde, d - timedelta(days=1)))
            desde = None
        d += timedelta(days=1)
    if desde is not None:
        out.append((desde, fin))
    return out


def suspendido_al_inicio(cid: int, ini: date) -> bool:
    """¿Llegó suspendido al primer día del periodo? (último log Suspendido/Activado antes de ese día)."""
    previos = [e for e in _eventos(cid) if e["f"] < ini]
    return bool(previos) and not previos[-1]["activo"]


def facturas_a_crear(fecha: date, ignorar_existentes: bool = False, historico: bool = False) -> list[dict]:
    _EVS.clear()
    clientes = filas(
        "SELECT u.id, u.nombre, u.estado, a.diapago, a.diafactura, a.tipopago, a.mora, a.reconexion, a.corteautomatico FROM usuarios u "
        "JOIN tblavisouser a ON a.cliente=u.id WHERE u.estado IN ('ACTIVO','SUSPENDIDO') AND a.diafactura > 0")
    servicios = defaultdict(list)
    for s in filas("SELECT s.id, s.idcliente, s.costo, s.descripcion, p.plan FROM tblservicios s "
                   "LEFT JOIN perfiles p ON p.id=s.idperfil"):
        servicios[int(s["idcliente"])].append(s)
    existentes = set()
    if historico:  # reconstruir un día pasado: cuentan las facturas que ya existían ANTES de ese día (p. ej. la prorrateada de un cliente nuevo)
        existentes = {(int(r["idcliente"]), r["vencimiento"]) for r in filas(
            "SELECT idcliente, vencimiento FROM facturas WHERE tipo=2 AND emitido < :f AND vencimiento > :f", f=fecha)}
        nuevos = {int(r["cliente"]) for r in filas("SELECT cliente FROM tblavisouser WHERE fecha_registro >= :f", f=fecha + timedelta(days=1))}
        clientes = [c for c in clientes if int(c["id"]) not in nuevos]
    elif not ignorar_existentes:
        existentes = {(int(r["idcliente"]), r["vencimiento"]) for r in filas(
            "SELECT idcliente, vencimiento FROM facturas WHERE tipo=2 AND vencimiento > :f", f=fecha)}
    # días de instalación que quedaron para la siguiente factura (instalados después de la facturación del mes)
    pend_inst = defaultdict(list)
    if not historico:
        try:
            import json as _json
            for x in filas("SELECT id, cliente, lineas FROM iw_prorrateo_pendiente WHERE factura_id IS NULL ORDER BY id"):
                pend_inst[int(x["cliente"])].append((int(x["id"]), [(d_, Decimal(m_)) for d_, m_ in _json.loads(x["lineas"])]))
        except Exception:  # noqa: BLE001  (la tabla aún no existe)
            pass
    out = []
    for c in clientes:
        venc = _proximo_pago(fecha, c["diapago"])
        emision = venc - timedelta(days=int(c["diafactura"]))
        if emision != fecha or (int(c["id"]), venc) in existentes:
            continue
        sv = servicios.get(int(c["id"]), [])
        total = sum((Decimal(s["costo"]) for s in sv), Decimal("0"))
        if not sv:
            continue  # sin servicios no hay qué facturar (los de costo 0, p. ej. cortesía, sí se facturan en 0)
        # periodo facturado = mes anterior al vencimiento (venc 01/12 -> noviembre); si estuvo suspendido parte del mes, solo días activos
        p_fin = venc.replace(day=1) - timedelta(days=1)
        p_ini = p_fin.replace(day=1)
        dias_mes = (p_fin - p_ini).days + 1
        # se cobran solo los días consumidos: los días con el servicio cortado se descuentan (Julio 2026-12-02)
        act = dias_activos(int(c["id"]), p_ini, min(p_fin, fecha))
        # ¿activo el día de emisión? (histórico: según logs; hoy: estado del cliente). Si está cortado, el recibo es
        # SOLO por los días consumidos antes del corte (p. ej. 1-4): para reactivar paga ese recibo y el que causó el corte
        prev_hoy = [e for e in _eventos(int(c["id"])) if e["f"] <= fecha]
        activo_hoy = (bool(prev_hoy[-1]["activo"]) if prev_hoy else True) if historico else c["estado"] == "ACTIVO"
        if activo_hoy and fecha < p_fin:  # lo que falta del mes desde la emisión se asume activo
            act += (p_fin - fecha).days
        if act <= 0:
            continue  # todo el mes cortado: no hay recibo
        nombres = [(s["descripcion"] or s["plan"] or "Servicio de internet").strip() for s in sv]
        items = list(nombres)
        lineas = [(n_, Decimal(s_["costo"] or 0)) for n_, s_ in zip(nombres, sv)]  # (descripción, monto) para la factura real
        prorrateo = None
        if 0 < act < dias_mes:
            total = (total * act / dias_mes).quantize(Decimal("0.01"))
            prorrateo = {"dias": act, "dias_mes": dias_mes, "desde": p_ini, "hasta": p_fin}
            items = [f"{i} ({act} de {dias_mes} días consumidos en {p_ini:%m/%Y}) S/ {(Decimal(s['costo']) * act / dias_mes):.2f}"
                     for i, s in zip(nombres, sv)]
            lineas = [(f"{i} ({act} de {dias_mes} días consumidos en {p_ini:%m/%Y})",
                       (Decimal(s["costo"] or 0) * act / dias_mes).quantize(Decimal("0.01"))) for i, s in zip(nombres, sv)]
            if lineas and sum(m for _, m in lineas) != total:  # el redondeo se ajusta en la 1ª línea para que cuadre con el total
                lineas[0] = (lineas[0][0], lineas[0][1] + total - sum(m for _, m in lineas))
        # planes promocionales: descuento de los primeros meses (Servicios › Promociones); luego vuelve al precio normal
        from . import promociones
        promos = promociones.de_servicios([int(s_["id"]) for s_ in sv])
        factor = Decimal(act) / Decimal(dias_mes) if 0 < act < dias_mes else Decimal(1)
        for s_ in sv:
            sp = promos.get(int(s_["id"]))
            ld = promociones.linea_descuento(sp, Decimal(s_["costo"] or 0), p_ini, factor) if sp else None
            if ld:
                lineas.append(ld)
                items.append(f"{ld[0]} S/ {ld[1]:.2f}")
                total += ld[1]
            av = promociones.aviso_fin(sp, Decimal(s_["costo"] or 0), p_ini) if sp else None
            if av:
                lineas.append(av)
                items.append(av[0])
        # días del mes anterior posteriores a su emisión que no se cobraron (estaba cortado al emitir y reconectó después,
        # p. ej. reconexión 29/10 -> 29-31/10): van como 1ª línea de este recibo
        pend, monto_pend = [], Decimal("0")
        m_fin = p_ini - timedelta(days=1)
        m_ini = m_fin.replace(day=1)
        emi_m = m_fin + timedelta(days=1) - timedelta(days=int(c["diafactura"]))
        prev_e = [e for e in _eventos(int(c["id"])) if e["f"] <= emi_m]
        if prev_e and not prev_e[-1]["activo"] and emi_m < m_fin:
            dm = (m_fin - m_ini).days + 1
            for a_, b_ in rangos_activos(int(c["id"]), emi_m + timedelta(days=1), m_fin):
                n = (b_ - a_).days + 1
                pend.append(f"{a_:%d}-{b_:%d/%m}" if a_ != b_ else f"{a_:%d/%m}")
                monto_pend += sum((Decimal(s_["costo"]) * n / dm for s_ in sv), Decimal("0"))
        if pend:
            monto_pend = monto_pend.quantize(Decimal("0.01"))
            items.insert(0, f"Días consumidos sin facturar ({' y '.join(pend)}) S/ {monto_pend:.2f}")
            lineas.insert(0, (f"Días consumidos sin facturar ({' y '.join(pend)})", monto_pend))
            total += monto_pend
            prorrateo = prorrateo or {"dias": act, "dias_mes": dias_mes, "desde": p_ini, "hasta": p_fin}
            prorrateo["pendientes"] = pend
        # cargos de Reconexión y Mora (montos de la plantilla/cliente; en 0 no se cobran) — Julio 2026-12-02
        from . import cargos
        mts = cargos.montos(int(c["id"]))
        emi_ant = p_ini - timedelta(days=int(c["diafactura"]))  # emisión del ciclo anterior
        if c.get("reconexion") == "on" and mts["reconexion"] > 0:
            evs_c = _eventos(int(c["id"]))
            for k, e in enumerate(evs_c):
                if e["activo"] and emi_ant < e["f"] <= fecha and k > 0 and not evs_c[k - 1]["activo"]:
                    corte = evs_c[k - 1]["f"]
                    items.append(f"{_textos()['reconexion']} - pago a destiempo (corte del {corte:%d/%m/%Y}, reconexión {e['f']:%d/%m/%Y}) "
                                 f"S/ {mts['reconexion']:.2f}")
                    total += mts["reconexion"]
                    lineas.append((f"{_textos()['reconexion']} (corte del {corte:%d/%m/%Y}, reconexión {e['f']:%d/%m/%Y})", mts["reconexion"]))
                    break
        if c.get("mora") == "on" and mts["mora"] > 0:
            ant = fila("SELECT id, vencimiento, pago FROM facturas WHERE idcliente=:c AND tipo=2 AND estado='pagado' AND vencimiento=:v",
                       c=int(c["id"]), v=p_ini)
            if ant and hasattr(ant["pago"], "year") and ant["pago"] > ant["vencimiento"] + timedelta(days=int(c["corteautomatico"] or 0)):
                items.append(f"{_textos()['mora']} Nº {int(ant['id']):08d} (venció {ant['vencimiento']:%d/%m/%Y}, pagada {ant['pago']:%d/%m/%Y}) "
                             f"S/ {mts['mora']:.2f}")
                total += mts["mora"]
                lineas.append((f"{_textos()['mora']} Nº {int(ant['id']):08d} (venció {ant['vencimiento']:%d/%m/%Y})", mts["mora"]))
        pend_ids = []
        for pid_, pl in pend_inst.get(int(c["id"]), []):
            pend_ids.append(pid_)
            for d_, m_ in reversed(pl):
                lineas.insert(0, (d_, m_))
                items.insert(0, f"{d_} S/ {m_:.2f}")
                total += m_
        out.append({"cliente": int(c["id"]), "nombre": c["nombre"], "emision": emision, "vence": venc,
                    "total": total, "items": items, "lineas": lineas, "prorrateo": prorrateo, "pendientes": pend_ids})
    return out


def _textos() -> dict:
    t = {x["setting"]: x["value"] for x in filas("SELECT setting, value FROM tblconfiguration WHERE setting IN ('reconexion_texto','mora_texto')")}
    return {"reconexion": t.get("reconexion_texto") or "Reconexión del servicio por Corte", "mora": t.get("mora_texto") or "Mora factura vencida"}


def cortes(fecha: date) -> list[dict]:
    out = []
    for r in filas(
        "SELECT u.id, u.nombre, a.meses, a.corteautomatico, COUNT(f.id) n, SUM(f.total) deuda, MIN(f.vencimiento) desde "
        "FROM usuarios u JOIN tblavisouser a ON a.cliente=u.id JOIN facturas f ON f.idcliente=u.id "
        "WHERE u.estado='ACTIVO' AND a.meses > 0 AND (f.estado='No pagado' OR f.pago >= :f) "
        "AND DATE_ADD(f.vencimiento, INTERVAL a.corteautomatico DAY) <= :f "
        "GROUP BY u.id HAVING n >= MAX(a.meses) ORDER BY deuda DESC", f=fecha):
        out.append(r)
    return out


def cortes_del_dia(fecha: date) -> list[dict]:
    """Como el cron de MikroWISP: el corte corre el día de pago + días de gracia de cada cliente (p. ej. día 1 + 3 = día 4,
    02:30) y suspende a los clientes ACTIVOS con `meses` o más facturas vencidas fuera de la gracia. Los demás días no
    corta a nadie: así, si el personal reactivó a alguien con deuda, no se le vuelve a cortar hasta el próximo ciclo.
    Verificado con el corte del 04/11/2026 de MikroWISP (440 suspendidos, todos con día 1 y 3 días de gracia)."""
    out = []
    datos = {int(x["cliente"]): x for x in filas("SELECT cliente, diapago, corteautomatico FROM tblavisouser")}
    from . import pagos
    con_promesa = pagos.promesas_vigentes()  # promesa de pago vigente: no se corta hasta su fecha límite
    for r_ in cortes(fecha):
        a = datos.get(int(r_["id"]))
        if not a or int(r_["id"]) in con_promesa:
            continue
        dia = max(1, min(int(a["diapago"] or 1), 28))
        vence = fecha.replace(day=dia)
        if vence + timedelta(days=int(a["corteautomatico"] or 0)) != fecha:
            continue
        # Como MikroWISP: el corte lo dispara la factura del ciclo actual (vence ese día de pago) impaga y con monto.
        # Un cliente con deuda vieja pero cuya factura del mes es 0 o ya está pagada no se corta (verificado con el corte del
        # 04/12/2026: 417 de 417 iguales; los 2 clientes con deuda antigua y factura del mes en 0 MikroWISP no los cortó).
        if valor("SELECT COUNT(*) FROM facturas WHERE idcliente=:c AND vencimiento=:v AND total > 0 "
                 "AND (estado='No pagado' OR pago >= :f)", c=r_["id"], v=vence, f=fecha):
            out.append(r_)
    return out


def comparar_con_real(fecha: date) -> dict:
    """Compara la simulación de un día pasado con las facturas que MikroWISP creó ese día."""
    sim = {x["cliente"]: x for x in facturas_a_crear(fecha, historico=True)}
    real = {int(r["idcliente"]): r for r in filas(
        "SELECT idcliente, total FROM facturas WHERE tipo=2 AND emitido=:f", f=fecha)}
    iguales = [c for c in sim if c in real and Decimal(real[c]["total"]) == sim[c]["total"]]
    return {"simuladas": len(sim), "reales": len(real), "iguales": len(iguales),
            "monto_distinto": [c for c in sim if c in real and Decimal(real[c]["total"]) != sim[c]["total"]],
            "solo_simulacion": [c for c in sim if c not in real], "solo_real": [c for c in real if c not in sim]}


# ---------------------------------------------------------------- Avisos (por el medio configurado en cada cliente)
MEDIOS = {0: (), 1: ("correo",), 2: ("sms",), 3: ("correo", "sms"), 4: ("telegram",), 5: ("correo", "telegram"), 6: ("telegram", "sms")}


def _medios(tipo, cli) -> list[str]:
    """Medios realmente usables: SMS necesita móvil, correo necesita email."""
    out = []
    for m in MEDIOS.get(int(tipo or 0), ()):
        if m == "sms" and (cli.get("movil") or "").strip():
            out.append("sms")
        elif m == "correo" and "@" in (cli.get("correo") or ""):
            out.append("correo")
        elif m == "telegram" and int(cli.get("id_telegram") or 0):
            out.append("telegram")
    return out


def avisos(fecha: date, historico: bool = False) -> dict:
    """Mensajes que tocan en `fecha`: aviso de nueva factura y recordatorios #1-#3 (días antes/después del vencimiento),
    cada uno por el medio de la configuración del cliente. Con historico=True reconstruye un día pasado
    (facturas emitidas ese día y deuda vigente a esa fecha)."""
    clientes = {int(c["id"]): c for c in filas(
        "SELECT u.id, u.nombre, u.movil, u.correo, u.estado, a.tipoaviso, a.tiporecordatorio, a.avisosms, a.avisosms2, a.avisosms3, a.corteautomatico, "
        "a.id_telegram FROM usuarios u JOIN tblavisouser a ON a.cliente=u.id WHERE u.estado<>'RETIRADO'")}
    nuevas = (filas("SELECT idcliente FROM facturas WHERE tipo=2 AND emitido=:f", f=fecha) if historico
              else [{"idcliente": x["cliente"]} for x in facturas_a_crear(fecha)])
    out = {"nueva_factura": defaultdict(int), "recordatorio": defaultdict(int), "detalle": []}
    # Ajustes › Facturación automática: «aviso de nueva factura siempre por correo y SMS» (sin importar la ficha del cliente)
    ambos = (valor("SELECT valor FROM iw_ajustes WHERE clave='aviso_factura_ambos'") or "") == "on"
    for x in nuevas:
        c = clientes.get(int(x["idcliente"]))
        if c:
            tipo = c["tipoaviso"]
            if ambos:
                tipo = {0: 3, 1: 3, 2: 3, 4: 5, 6: 6}.get(int(tipo or 0), tipo)  # agrega correo y SMS (Telegram se conserva si lo tenía)
            for m in _medios(tipo, c):
                out["nueva_factura"][m] += 1
    impagas = filas("SELECT idcliente, vencimiento, total FROM facturas WHERE tipo=2 AND emitido<=:f AND "
                    "(estado='No pagado' OR (estado='pagado' AND pago>=:f)) AND vencimiento BETWEEN :d AND :h",
                    f=fecha, d=fecha - timedelta(days=30), h=fecha + timedelta(days=15))
    ya = set()
    for fx in impagas:
        c = clientes.get(int(fx["idcliente"]))
        if not c or int(fx["idcliente"]) in ya:
            continue
        from .notificar import dia_recordatorio, regla_dias
        for i in (1, 2, 3):
            if dia_recordatorio(i, fx["vencimiento"], c, regla_dias(i)) == fecha:  # uno por cada recordatorio que cae ese día
                for m in _medios(c["tiporecordatorio"], c):
                    out["recordatorio"][m] += 1
                ya.add(int(fx["idcliente"]))
    out["nueva_factura"], out["recordatorio"] = dict(out["nueva_factura"]), dict(out["recordatorio"])
    return out
