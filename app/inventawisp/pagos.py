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
    from . import notificar  # confirmación de pago (Mensajeria › Configuración de mensajes); nunca frena el cobro
    notificar.notificar_async("pago", cliente_id, max(int(f["id"]) for f in facts))
    return {"facturas": len(facts), "total": total, "legales": legales}


def tabla_promesas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_promesas (id INT AUTO_INCREMENT PRIMARY KEY, idfactura INT NOT NULL, idcliente INT NOT NULL, "
                       "fechalimite DATE NOT NULL, descripcion TEXT, operador INT NOT NULL, creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))
        # estado: activa (vigente), cumplida (pagó), vencida (no pagó: se volvió a cortar), eliminada
        c.execute(text("ALTER TABLE iw_promesas ADD COLUMN IF NOT EXISTS estado VARCHAR(10) NOT NULL DEFAULT 'activa'"))
        c.execute(text("ALTER TABLE iw_promesas ADD COLUMN IF NOT EXISTS cerrada DATETIME NULL"))


def activar_si_pagado(cid: int, operador_id: int, origen: str = "pago") -> str:
    """Como MikroWISP al registrar un pago: si el cliente estaba SUSPENDIDO y ya no debe nada, se activa en el sistema,
    en RADIUS y en el MikroTik (sale de la lista morosos). Devuelve el texto del MikroTik ('' si no hizo falta activar)."""
    from . import crud
    with engine.begin() as c:
        if c.execute(text("SELECT COUNT(*) FROM facturas WHERE idcliente=:c AND estado='No pagado'"), {"c": cid}).scalar():
            return ""
        if not c.execute(text("UPDATE usuarios SET estado='ACTIVO' WHERE id=:c AND estado='SUSPENDIDO'"), {"c": cid}).rowcount:
            return ""
    __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)
    try:
        from . import provision as _prov
        mk = _prov.seguro(_prov.estado_cliente, cid, False) or ""
    except Exception:  # noqa: BLE001
        mk = ""
    crud.log(cid, operador_id, f"Servicio Activado por {origen}" + (f" | {mk}" if mk else " (pendiente de aplicar en el MikroTik)"))
    from . import notificar
    notificar.notificar_async("reconexion", cid)
    return mk or "activado"


def promesa(cid: int, factura_ids: list[int], limite, descripcion: str, operador_id: int, origen: str = "") -> str:
    """Promesa de pago (máx. 20 días): el cliente se activa ya en el sistema y en el MikroTik; si al vencer la fecha límite
    la factura sigue impaga, el corte automático de las 02:30 lo vuelve a suspender (como 'CORTE AUTOMÁTICO PROMESA PAGO')."""
    from . import crud
    tabla_promesas()
    with engine.begin() as c:
        for fid in factura_ids:
            c.execute(text("INSERT INTO iw_promesas (idfactura, idcliente, fechalimite, descripcion, operador) VALUES (:f, :c, :l, :d, :o)"),
                      {"f": fid, "c": cid, "l": limite, "d": descripcion, "o": operador_id})
        activado = c.execute(text("UPDATE usuarios SET estado='ACTIVO' WHERE id=:c AND estado='SUSPENDIDO'"), {"c": cid}).rowcount
    mk = ""
    if activado:
        __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)
        from . import provision as _prov
        mk = _prov.seguro(_prov.estado_cliente, cid, False) or ""
    crud.log(cid, operador_id, f"Promesa de pago{origen} hasta {limite:%d/%m/%Y} - Facturas: {', '.join(map(str, factura_ids))}"
             + ((" · Servicio Activado" + (f" | {mk}" if mk else " (pendiente de aplicar en el MikroTik)")) if activado else ""))
    return mk


def promesas_vigentes() -> set[int]:
    """Clientes con una promesa activa cuya fecha límite aún no pasó: el corte normal no los toca."""
    tabla_promesas()
    from .db import filas
    return {int(x["idcliente"]) for x in filas(
        "SELECT p.idcliente FROM iw_promesas p JOIN facturas f ON f.id=p.idfactura "
        "WHERE p.estado='activa' AND p.fechalimite >= CURDATE() AND f.estado='No pagado'")}


def cerrar_promesas(m: str = "activo") -> list[dict]:
    """Corte por promesa vencida (corre con el corte automático). Promesas cuya factura ya se pagó → cumplida.
    Fecha límite pasada y factura impaga → vencida y el cliente se suspende (sistema, RADIUS y MikroTik)."""
    from . import crud
    from .db import filas
    tabla_promesas()
    hechos = []
    if m == "activo":
        with engine.begin() as c:
            c.execute(text("UPDATE iw_promesas p JOIN facturas f ON f.id=p.idfactura SET p.estado='cumplida', p.cerrada=NOW() "
                           "WHERE p.estado='activa' AND f.estado<>'No pagado'"))
    for p in filas("SELECT p.id, p.idcliente, p.fechalimite, u.estado, u.nombre FROM iw_promesas p JOIN facturas f ON f.id=p.idfactura "
                   "JOIN usuarios u ON u.id=p.idcliente WHERE p.estado='activa' AND p.fechalimite < CURDATE() AND f.estado='No pagado'"):
        cid = int(p["idcliente"])
        mk = ""
        if m == "activo":
            with engine.begin() as c:
                c.execute(text("UPDATE iw_promesas SET estado='vencida', cerrada=NOW() WHERE id=:i"), {"i": p["id"]})
                n = c.execute(text("UPDATE usuarios SET estado='SUSPENDIDO' WHERE id=:i AND estado='ACTIVO'"), {"i": cid}).rowcount
                if n:
                    c.execute(text("UPDATE tblavisouser SET fecha_suspendido=NOW() WHERE cliente=:i"), {"i": cid})
            if n:
                __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)
                from . import provision as _prov
                mk = _prov.seguro(_prov.estado_cliente, cid, True) or ""
                crud.log(cid, 0, f"Servicio Suspendido (promesa de pago vencida el {p['fechalimite']:%d/%m/%Y})" + (f" | {mk}" if mk else ""))
        hechos.append({"cliente": cid, "nombre": p["nombre"], "promesa": int(p["id"]), "limite": p["fechalimite"], "mikrotik": mk})
    return hechos
