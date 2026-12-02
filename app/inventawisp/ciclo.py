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


def facturas_a_crear(fecha: date, ignorar_existentes: bool = False) -> list[dict]:
    clientes = filas(
        "SELECT u.id, u.nombre, a.diapago, a.diafactura, a.tipopago FROM usuarios u "
        "JOIN tblavisouser a ON a.cliente=u.id WHERE u.estado='ACTIVO' AND a.diafactura > 0")
    servicios = defaultdict(list)
    for s in filas("SELECT s.idcliente, s.costo, s.descripcion, p.plan FROM tblservicios s "
                   "LEFT JOIN perfiles p ON p.id=s.idperfil"):
        servicios[int(s["idcliente"])].append(s)
    existentes = set()
    if not ignorar_existentes:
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
    sim = {x["cliente"]: x for x in facturas_a_crear(fecha, ignorar_existentes=True)}
    real = {int(r["idcliente"]): r for r in filas(
        "SELECT idcliente, total FROM facturas WHERE tipo=2 AND emitido=:f", f=fecha)}
    iguales = [c for c in sim if c in real and Decimal(real[c]["total"]) == sim[c]["total"]]
    return {"simuladas": len(sim), "reales": len(real), "iguales": len(iguales),
            "monto_distinto": [c for c in sim if c in real and Decimal(real[c]["total"]) != sim[c]["total"]],
            "solo_simulacion": [c for c in sim if c not in real], "solo_real": [c for c in real if c not in sim]}
