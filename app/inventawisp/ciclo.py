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

from .db import filas


def _proximo_pago(fecha: date, dia: int) -> date:
    dia = max(1, min(int(dia or 1), 28))
    p = fecha.replace(day=dia)
    if p <= fecha:
        p = (p.replace(day=1) + timedelta(days=32)).replace(day=dia)
    return p


def facturas_a_crear(fecha: date, ignorar_existentes: bool = False, historico: bool = False) -> list[dict]:
    clientes = filas(
        "SELECT u.id, u.nombre, a.diapago, a.diafactura, a.tipopago FROM usuarios u "
        "JOIN tblavisouser a ON a.cliente=u.id WHERE u.estado='ACTIVO' AND a.diafactura > 0")
    servicios = defaultdict(list)
    for s in filas("SELECT s.idcliente, s.costo, s.descripcion, p.plan FROM tblservicios s "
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
        out.append({"cliente": int(c["id"]), "nombre": c["nombre"], "emision": emision, "vence": venc,
                    "total": total, "items": [(s["descripcion"] or s["plan"] or "Servicio de internet").strip()
                                              for s in sv]})
    return out


def cortes(fecha: date) -> list[dict]:
    out = []
    for r in filas(
        "SELECT u.id, u.nombre, a.meses, a.corteautomatico, COUNT(f.id) n, SUM(f.total) deuda, MIN(f.vencimiento) desde "
        "FROM usuarios u JOIN tblavisouser a ON a.cliente=u.id JOIN facturas f ON f.idcliente=u.id "
        "WHERE u.estado='ACTIVO' AND a.meses > 0 AND f.estado='No pagado' "
        "AND DATE_ADD(f.vencimiento, INTERVAL a.corteautomatico DAY) < :f "
        "GROUP BY u.id HAVING n >= MAX(a.meses) ORDER BY deuda DESC", f=fecha):
        out.append(r)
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
        "SELECT u.id, u.nombre, u.movil, u.correo, u.estado, a.tipoaviso, a.tiporecordatorio, a.avisosms, a.avisosms2, a.avisosms3, "
        "a.id_telegram FROM usuarios u JOIN tblavisouser a ON a.cliente=u.id WHERE u.estado<>'RETIRADO'")}
    nuevas = (filas("SELECT idcliente FROM facturas WHERE tipo=2 AND emitido=:f", f=fecha) if historico
              else [{"idcliente": x["cliente"]} for x in facturas_a_crear(fecha)])
    out = {"nueva_factura": defaultdict(int), "recordatorio": defaultdict(int), "detalle": []}
    for x in nuevas:
        c = clientes.get(int(x["idcliente"]))
        if c:
            for m in _medios(c["tipoaviso"], c):
                out["nueva_factura"][m] += 1
    impagas = filas("SELECT idcliente, vencimiento, total FROM facturas WHERE tipo=2 AND emitido<=:f AND "
                    "(estado='No pagado' OR (estado='pagado' AND pago>=:f)) AND vencimiento BETWEEN :d AND :h",
                    f=fecha, d=fecha - timedelta(days=30), h=fecha + timedelta(days=15))
    ya = set()
    for fx in impagas:
        c = clientes.get(int(fx["idcliente"]))
        if not c or int(fx["idcliente"]) in ya:
            continue
        for k in ("avisosms", "avisosms2", "avisosms3"):
            n = int(c[k] or 0)
            if n and fx["vencimiento"] + timedelta(days=n) == fecha:  # MikroWISP envía uno por cada recordatorio que cae ese día
                for m in _medios(c["tiporecordatorio"], c):
                    out["recordatorio"][m] += 1
                ya.add(int(fx["idcliente"]))
    out["nueva_factura"], out["recordatorio"] = dict(out["nueva_factura"]), dict(out["recordatorio"])
    return out
