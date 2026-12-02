"""Registro de pagos, igual que lo guarda MikroWISP.

Por cada factura pagada:
- `facturas`: estado='pagado', pago=fecha, cobrado=total, forma, y Nº legal si no tenía
  (correlativo de tblconfiguration.nfacturalegal, que se asigna al pagar).
- `operaciones`: una fila con el pago (nfactura, idcliente, fecha, operador, nº de operación,
  forma, monto).
Todo dentro de una transacción con el correlativo bloqueado.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import bindparam, text

from .db import engine, filas

FORMAS = ["Efectivo Oficina/Sucursal", "BCP", "culqui", "Transferencia", "Yape", "Plin"]


class ErrorPago(Exception):
    pass


def facturas_pendientes(cliente_id: int) -> list[dict]:
    return filas(
        "SELECT id, legal, emitido, vencimiento, total FROM facturas "
        "WHERE idcliente=:c AND estado='No pagado' ORDER BY vencimiento, id", c=cliente_id)


def registrar(cliente_id: int, factura_ids: list[int], forma: str, operacion: str,
              fecha: datetime, operador_id: int) -> dict:
    if not factura_ids:
        raise ErrorPago("Selecciona al menos una factura")
    if forma not in FORMAS:
        raise ErrorPago("Forma de pago no válida")
    with engine.begin() as c:
        facts = [dict(r._mapping) for r in c.execute(text(
            "SELECT id, legal, total, estado, idcliente FROM facturas WHERE id IN :ids FOR UPDATE"
        ).bindparams(bindparam("ids", expanding=True)), {"ids": factura_ids})]
        if len(facts) != len(set(factura_ids)):
            raise ErrorPago("Alguna factura no existe")
        for f in facts:
            if int(f["idcliente"]) != cliente_id:
                raise ErrorPago(f"La factura {f['id']} no es de este cliente")
            if f["estado"] != "No pagado":
                raise ErrorPago(f"La factura {f['id']} ya está {f['estado']}")
        sig = int(c.execute(text(
            "SELECT value FROM tblconfiguration WHERE setting='nfacturalegal' FOR UPDATE")).scalar() or 0)
        total = Decimal("0")
        legales = []
        for f in sorted(facts, key=lambda x: x["id"]):
            legal = f["legal"]
            if not legal:
                legal = sig
                sig += 1
            legales.append(legal)
            c.execute(text(
                "UPDATE facturas SET estado='pagado', pago=:p, cobrado=total, forma=:fo, legal=:l WHERE id=:i"),
                {"p": fecha.date(), "fo": forma, "l": legal, "i": f["id"]})
            c.execute(text(
                "INSERT INTO operaciones (nfactura, idcliente, fecha_pago, operador, transaccion, meses, forma_pago, "
                " descripcion, cobrado, comision, saldo, descripcion_pago, estado_invoice, idmoneda, tipo_pago) "
                "VALUES (:f, :c, :fp, :op, :tr, 1, :fo, '', :m, 0, 0, '', 0, 1, 0)"),
                {"f": f["id"], "c": cliente_id, "fp": fecha, "op": operador_id, "tr": operacion[:60],
                 "fo": forma, "m": f["total"]})
            total += Decimal(f["total"])
        c.execute(text("UPDATE tblconfiguration SET value=:v WHERE setting='nfacturalegal'"), {"v": str(sig)})
    return {"facturas": len(facts), "total": total, "legales": legales}
