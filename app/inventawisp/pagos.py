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

FORMAS_EXTRA = ["culqui", "Transferencia", "Yape", "Plin"]


def formas() -> list[dict]:
    """Formas de pago como en MikroWISP: las de Ajustes > Pasarelas (con su detalle) y algunas extra."""
    out = [{"nombre": x["pasarela"], "detalles": [d for d in (x["dsp1"], x["dsp2"], x["dsp3"], x["dsp4"]) if d]}
           for x in filas("SELECT pasarela, dsp1, dsp2, dsp3, dsp4 FROM pasarelaotros ORDER BY id")]
    nombres = {x["nombre"] for x in out}
    return out + [{"nombre": f, "detalles": []} for f in FORMAS_EXTRA if f not in nombres]


FORMAS = ["Efectivo Oficina/Sucursal", "BCP"] + FORMAS_EXTRA


class ErrorPago(Exception):
    pass


def facturas_pendientes(cliente_id: int) -> list[dict]:
    return filas(
        "SELECT id, legal, emitido, vencimiento, total FROM facturas "
        "WHERE idcliente=:c AND estado='No pagado' ORDER BY vencimiento, id", c=cliente_id)


def registrar(cliente_id: int, factura_ids: list[int], forma: str, operacion: str,
              fecha: datetime, operador_id: int, comision: Decimal = Decimal("0"), notas: str = "",
              detalle: str = "") -> dict:
    if not factura_ids:
        raise ErrorPago("Selecciona al menos una factura")
    if forma not in [f["nombre"] for f in formas()] + FORMAS:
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
                "VALUES (:f, :c, :fp, :op, :tr, 1, :fo, :no, :m, :co, 0, :de, 0, 1, 0)"),
                {"f": f["id"], "c": cliente_id, "fp": fecha, "op": operador_id, "tr": operacion[:60],
                 "fo": forma, "m": f["total"], "co": comision, "no": notas, "de": detalle})
            total += Decimal(f["total"])
        c.execute(text("UPDATE tblconfiguration SET value=:v WHERE setting='nfacturalegal'"), {"v": str(sig)})
    # comprobante electrónico automático, como MikroWISP (según la ficha del cliente); nunca frena el cobro
    try:
        from . import sunat
        sunat.emitir_al_pagar([int(f["id"]) for f in facts])
    except Exception:  # noqa: BLE001
        pass
    return {"facturas": len(facts), "total": total, "legales": legales}


def tabla_promesas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_promesas (id INT AUTO_INCREMENT PRIMARY KEY, idfactura INT NOT NULL, idcliente INT NOT NULL, "
                       "fechalimite DATE NOT NULL, descripcion TEXT, operador INT NOT NULL, creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))
