"""API compatible con MikroWISP v1 (https://mikrowisp.docs.apiary.io): POST /api/v1/<Método> con JSON y "token".

El token es el "Token API" de un operador con "Activar acceso API" (login.token_api / login.api), igual que en
MikroWISP, así las aplicaciones que ya usan la API (p. ej. la de pagos BCP con PaidInvoice) pueden apuntar aquí.
Igual que el resto de InventaWISP: suspender/activar cambian la base pero aún no tocan los MikroTik, y los SMS
quedan como "pendiente".
"""
import json
from datetime import date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from . import crud, pagos
from .db import engine, fila, filas, valor

r = APIRouter()


def _ok(**d):
    return JSONResponse({"estado": "exito", **d})


def _err(msg, code=200):
    return JSONResponse({"estado": "error", "mensaje": msg}, status_code=code)


def _num(v):
    return str(Decimal(v or 0).quantize(Decimal("0.01")))


def _fecha(v):
    return "" if not v or str(v).startswith("0000") else str(v)[:19]


def _estado_fac(f):
    if f["estado"] == "No pagado" and f["vencimiento"] and str(f["vencimiento"])[:4] != "0000" and f["vencimiento"] < date.today():
        return "vencido"
    return f["estado"]


def _factura(f):
    return {"id": int(f["id"]), "legal": int(f["legal"] or 0), "idcliente": int(f["idcliente"]), "emitido": _fecha(f["emitido"]),
            "vencimiento": _fecha(f["vencimiento"]), "total": _num(f["total"]), "estado": _estado_fac(f), "cobrado": _num(f["cobrado"]),
            "impuesto": _num(f["iva_igv"]), "oxxo_referencia": f.get("oxxo_referencia") or "",
            "barcode_cobro_digital": f.get("barcode_cobro_digital") or "", "fechapago": _fecha(f["pago"]),
            "subtotal": _num(f["sub_total"]), "subtotal2": f"S/. {Decimal(f['sub_total'] or 0):,.2f}",
            "total2": f"S/. {Decimal(f['total'] or 0):,.2f}", "impuesto2": f"S/. {Decimal(f['iva_igv'] or 0):,.2f}",
            "formapago": f["forma"] or ""}


@r.post("/api/v1/{metodo}")
async def api(request: Request, metodo: str):
    try:
        d = await request.json()
        if not isinstance(d, dict):
            raise ValueError
    except (ValueError, json.JSONDecodeError):
        return _err("El cuerpo debe ser JSON")
    tok = str(d.get("token") or "")
    op = fila("SELECT id, username FROM login WHERE token_api=:t AND token_api<>'' AND api=1 AND estado=1", t=tok) if tok else None
    if not op:
        return _err("Token no válido o acceso API desactivado", 401)
    fn = METODOS.get(metodo)
    if not fn:
        return _err(f"Método '{metodo}' no existe")
    try:
        return fn(d, int(op["id"]))
    except (KeyError, ValueError, TypeError) as e:
        return _err(f"Datos incompletos o no válidos: {e}")
    except pagos.ErrorPago as e:
        return _err(str(e))


# ---------------------------------------------------------------- facturas
def get_invoices(d, op):
    cond, p = ["1=1"], {}
    est = str(d.get("estado", ""))
    if est != "":
        cond.append("estado=:e"); p["e"] = {"0": "pagado", "1": "No pagado", "2": "anulado"}[est]
    if d.get("idcliente"):
        cond.append("idcliente=:c"); p["c"] = int(d["idcliente"])
    if d.get("fechapago"):
        cond.append("pago=:fp"); p["fp"] = d["fechapago"]
    if d.get("formapago"):
        cond.append("forma=:fo"); p["fo"] = d["formapago"]
    lim = int(d.get("limit") or 25)
    pag = int(d.get("pagina") or 0)
    lista = filas(f"SELECT * FROM facturas WHERE {' AND '.join(cond)} ORDER BY id DESC LIMIT :l OFFSET :o", l=lim, o=pag * lim, **p)
    return _ok(facturas=[_factura(f) for f in lista])


def get_invoice(d, op):
    f = fila("SELECT * FROM facturas WHERE id=:i", i=int(d["idfactura"]))
    return _ok(factura=_factura(f)) if f else _err("Factura no encontrada")


def create_invoice(d, op):
    cid = int(d["idcliente"])
    venc = datetime.strptime(d["vencimiento"], "%Y-%m-%d").date()
    if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
        return _err("Cliente no encontrado")
    items = [(x["descripcion"], Decimal(x["costo"] or 0)) for x in filas("SELECT descripcion, costo FROM tblservicios WHERE idcliente=:i", i=cid)]
    total = sum((m for _, m in items), Decimal(0))
    if total <= 0:
        return _err("El cliente no tiene servicios con costo")
    sub = (total / Decimal("1.18")).quantize(Decimal("0.01"))
    with engine.begin() as c:
        fid = c.execute(text("INSERT INTO facturas (legal, idcliente, emitido, vencimiento, pago, total, forma, estado, tipo, cobrado, iva_igv, "
                             "sub_total, impuesto, saldo, moneda) VALUES (0, :c, CURDATE(), :v, '0000-00-00', :t, '', 'No pagado', 2, 0, :i, :s, 'NO', 0, 1)"),
                        {"c": cid, "v": venc, "t": total, "i": total - sub, "s": sub}).lastrowid
        for de, m in items:
            c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, impuesto911, "
                           "clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :m, 0, 1, 18, 0, 0, '', 0, 0)"), {"f": fid, "d": de, "m": m})
    crud.log(cid, op, f"Nueva factura de servicios creado vía API - Factura ID: {fid}")
    return _ok(idfactura=fid, mensaje=f"Nueva factura de servicios creado vía API - Factura ID: {fid}")


def promesa_pago(d, op):
    fid = int(d["idfactura"])
    lim = datetime.strptime(d["fechalimite"], "%Y-%m-%d").date()
    if lim > date.today() + timedelta(days=20):
        return _err("La fecha límite no puede ser mayor a 20 días")
    f = fila("SELECT idcliente, estado FROM facturas WHERE id=:i", i=fid)
    if not f or f["estado"] != "No pagado":
        return _err("Factura no encontrada o ya pagada")
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_promesas (id INT AUTO_INCREMENT PRIMARY KEY, idfactura INT NOT NULL, idcliente INT NOT NULL, "
                       "fechalimite DATE NOT NULL, descripcion TEXT, operador INT NOT NULL, creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))
        c.execute(text("INSERT INTO iw_promesas (idfactura, idcliente, fechalimite, descripcion, operador) VALUES (:f, :c, :l, :d, :o)"),
                  {"f": fid, "c": f["idcliente"], "l": lim, "d": d.get("descripcion", ""), "o": op})
    crud.log(int(f["idcliente"]), op, f"Promesa de pago vía API hasta {lim} - Factura ID: {fid}")
    return _ok(mensaje="Promesa de pago registrado correctamente.")


def paid_invoice(d, op):
    fid = int(d["idfactura"])
    f = fila("SELECT idcliente, total, estado FROM facturas WHERE id=:i", i=fid)
    if not f:
        return _err("Factura no encontrada")
    if d.get("cantidad") not in (None, "") and Decimal(str(d["cantidad"])) < Decimal(f["total"]):
        return _err("Pago parcial no disponible todavía en InventaWISP: envía el total de la factura")
    fecha = datetime.strptime(d["fecha"], "%Y-%m-%d %H:%M:%S") if d.get("fecha") else datetime.now()
    pagos.registrar(int(f["idcliente"]), [fid], str(d["pasarela"]), str(d.get("idtransaccion", "")), fecha, op,
                    comision=Decimal(str(d.get("comision") or 0)), notas="Pago vía API")
    cid = int(f["idcliente"])
    if valor("SELECT estado FROM usuarios WHERE id=:i", i=cid) == "SUSPENDIDO" and \
            not valor("SELECT COUNT(*) FROM facturas WHERE idcliente=:i AND estado='No pagado'", i=cid):
        with engine.begin() as c:
            c.execute(text("UPDATE usuarios SET estado='ACTIVO' WHERE id=:i"), {"i": cid})
        __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)
        crud.log(cid, op, "Servicio Activado por pago vía API (pendiente de aplicar en el MikroTik)")
    crud.log(cid, op, f"Pago registrado vía API ({d['pasarela']}) - Factura ID: {fid}")
    return _ok(mensaje="Pago registrado correctamente.")


def delete_invoice(d, op):
    fid = int(d["idfactura"])
    f = fila("SELECT idcliente, estado FROM facturas WHERE id=:i", i=fid)
    if not f or f["estado"] != "No pagado":
        return _err("Solo se pueden eliminar facturas no pagadas")
    with engine.begin() as c:
        c.execute(text("DELETE FROM facturaitems WHERE idfactura=:i"), {"i": fid})
        c.execute(text("DELETE FROM facturas WHERE id=:i"), {"i": fid})
    crud.log(int(f["idcliente"]), op, f"Factura eliminada vía API - Nº: {fid}")
    return _ok(mensaje="Factura eliminado correctamente.")


def delete_transaccion(d, op):
    fid = int(d["factura"])
    f = fila("SELECT idcliente FROM facturas WHERE id=:i", i=fid)
    if not f or not valor("SELECT COUNT(*) FROM operaciones WHERE nfactura=:i", i=fid):
        return _err("La factura no tiene pagos")
    with engine.begin() as c:
        c.execute(text("DELETE FROM operaciones WHERE nfactura=:i"), {"i": fid})
        c.execute(text("UPDATE facturas SET estado='No pagado', cobrado=0, pago='0000-00-00', forma='' WHERE id=:i"), {"i": fid})
    crud.log(int(f["idcliente"]), op, f"Pago eliminado vía API - Factura ID: {fid}")
    return _ok(mensaje="Pago eliminado correctamente.")


def reportes_pago(d, op):
    lista = filas("SELECT r.id, r.idcliente, r.asunto, r.fecha, r.lugar, r.tipo, r.transaccion, r.total, r.mensaje, r.estado, r.nfactura, "
                  "u.nombre, u.correo, u.movil, u.cedula FROM reporte r LEFT JOIN usuarios u ON u.id=r.idcliente "
                  "WHERE r.idcliente=:c AND r.estado=:e ORDER BY r.id DESC", c=int(d["idcliente"]), e=int(d["estado"]))
    return _ok(reportes=[{**{k: (str(v) if isinstance(v, (date, datetime)) else v) for k, v in x.items()}, "total": _num(x["total"])} for x in lista])


# ---------------------------------------------------------------- clientes
def new_user(d, op):
    nombre = str(d["nombre"]).strip()
    if not nombre:
        return _err("El nombre es obligatorio")
    datos = {"nombre": nombre, "cedula": d.get("cedula", ""), "correo": d.get("correo", ""), "telefono": d.get("telefono", ""),
             "movil": d.get("movil", ""), "direccion_principal": d.get("direccion_principal", ""), "estado": "ACTIVO", "pasarela": ""}
    cid = crud.guardar("usuarios", "id", 0, crud.completar("usuarios", datos))
    crud.guardar("tblavisouser", "id", 0, crud.completar("tblavisouser", {"cliente": cid}))
    crud.log(cid, op, f"Nuevo cliente registrado vía API ({nombre})")
    return _ok(mensaje="El cliente fué registrado correctamente.", idcliente=cid)


def get_clients_details(d, op):
    cond, p = [], {}
    if d.get("idcliente"):
        cond.append("id=:i"); p["i"] = int(d["idcliente"])
    if d.get("telefono"):
        cond.append("(telefono=:t OR movil=:t)"); p["t"] = str(d["telefono"])
    if d.get("cedula"):
        cond.append("cedula=:c"); p["c"] = str(d["cedula"])
    if not cond:
        return _err("Indica idcliente, telefono o cedula")
    out = []
    for u in filas(f"SELECT id, nombre, estado, correo, telefono, movil, cedula, pasarela, codigo, direccion_principal FROM usuarios WHERE {' OR '.join(cond)} LIMIT 20", **p):
        servs = filas("SELECT s.id, s.idperfil, s.nodo, s.costo, s.ipap, s.mac, s.ip, s.instalado, s.pppuser, s.ppppass, s.tiposervicio, s.status_user, "
                      "s.coordenadas, s.direccion, s.snmp_comunidad, p.plan perfil FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:i", i=u["id"])
        nop = fila("SELECT COUNT(*) n, COALESCE(SUM(total),0) t FROM facturas WHERE idcliente=:i AND estado='No pagado'", i=u["id"])
        out.append({**{k: v for k, v in u.items()}, "id": int(u["id"]),
                    "servicios": [{**{k: (str(v) if isinstance(v, (date, Decimal)) else v) for k, v in s.items()}, "costo": _num(s["costo"])} for s in servs],
                    "facturacion": {"facturas_nopagadas": int(nop["n"]), "total_facturas": _num(nop["t"])}})
    return _ok(datos=out)


def update_user(d, op):
    cid = int(d["idcliente"])
    campos = {k: v for k, v in (d.get("datos") or {}).items() if k in ("nombre", "correo", "telefono", "movil", "cedula", "codigo", "direccion_principal")}
    if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
        return _err("Cliente no encontrado")
    if campos:
        crud.guardar("usuarios", "id", cid, campos)
        crud.log(cid, op, "Datos del cliente actualizados vía API")
    return _ok(mensaje="Datos actualizados correctamente.")


def _estado_cliente(d, op, nuevo, texto):
    cid = int(d["idcliente"])
    if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
        return _err("Cliente no encontrado")
    with engine.begin() as c:
        c.execute(text("UPDATE usuarios SET estado=:e WHERE id=:i"), {"e": nuevo, "i": cid})
        if nuevo == "SUSPENDIDO":
            c.execute(text("UPDATE tblavisouser SET fecha_suspendido=NOW() WHERE cliente=:i"), {"i": cid})
    __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)
    crud.log(cid, op, f"{texto} vía API (pendiente de aplicar en el MikroTik)")
    return _ok(mensaje=f"Cliente {'Activado' if nuevo == 'ACTIVO' else 'Suspendido'} correctamente.")


def active_service(d, op):
    return _estado_cliente(d, op, "ACTIVO", "Servicio Activado")


def suspend_service(d, op):
    return _estado_cliente(d, op, "SUSPENDIDO", "Servicio Suspendido")


# ---------------------------------------------------------------- instalaciones
def new_preregistro(d, op):
    datos = {"cliente": d["cliente"], "cedula": d["cedula"], "direccion": d["direccion"], "telefono": d.get("telefono", ""),
             "movil": d.get("movil", ""), "email": d.get("email", ""), "notas": d.get("notas", ""), "estate": "PENDIENTE",
             "fecha_ingreso": datetime.now(), "fecha_instalacion": d.get("fecha_instalacion") or datetime.now()}
    iid = crud.guardar("instalaciones", "id", 0, crud.completar("instalaciones", datos))
    return _ok(idregistro=iid, mensaje="Operación exitosa.")


def list_install(d, op):
    cond, p = ["1=1"], {}
    if d.get("estado"):
        cond.append("estate=:e"); p["e"] = d["estado"]
    if d.get("cedula"):
        cond.append("cedula=:c"); p["c"] = str(d["cedula"])
    lista = filas(f"SELECT * FROM instalaciones WHERE {' AND '.join(cond)} ORDER BY id DESC LIMIT 500", **p)
    lista = [{k: (str(v) if isinstance(v, (date, datetime, Decimal)) else v) for k, v in x.items()} for x in lista]
    return _ok(instalaciones=lista, mensaje=f"Se ha encontrado {len(lista)}  Registros.")


# ---------------------------------------------------------------- tickets
def new_ticket(d, op):
    cid = int(d["idcliente"])
    if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
        return _err("Cliente no encontrado")
    ahora = datetime.now()
    tid = crud.guardar("soporte", "id", 0, crud.completar("soporte", {
        "idcliente": cid, "dp": int(d.get("dp") or 1), "asunto": d["asunto"], "fecha_soporte": ahora, "estado": "abierto",
        "solicitante": d.get("solicitante", ""), "fechavisita": d["fechavisita"], "turno": d["turno"], "agendado": d["agendado"],
        "lastdate": ahora, "operador": ""}))
    crud.guardar("ticket", "id", 0, crud.completar("ticket", {"idticket": tid, "contenido": d["contenido"], "fecha_hora": ahora,
                                                             "idtecnico": op, "nota": 0}))
    crud.log(cid, op, f"Nuevo ticket de soporte vía API #{tid}")
    return _ok(idticket=str(tid), mensaje="Ticket Registrado correctamente.")


def close_ticket(d, op):
    tid = int(d["idticket"])
    if not valor("SELECT COUNT(*) FROM soporte WHERE id=:i", i=tid):
        return _err("Ticket no encontrado")
    with engine.begin() as c:
        c.execute(text("UPDATE soporte SET estado='cerrado', fecha_cerrado=NOW(), motivo_cierre=:m WHERE id=:i"),
                  {"m": d.get("motivo_cierre", ""), "i": tid})
    return _ok(mensaje="Ticket cerrado correctamente.")


def list_ticket(d, op):
    cid = int(d["idcliente"])
    ts = filas("SELECT id, idcliente, asunto, fecha_soporte, estado, fecha_cerrado, solicitante, fechavisita, turno, agendado, lastdate, dp, "
               "motivo_cierre FROM soporte WHERE idcliente=:i ORDER BY id DESC", i=cid)
    ts = [{k: (str(v) if isinstance(v, (date, datetime)) else v) for k, v in x.items()} for x in ts]
    cnt = lambda e: sum(1 for x in ts if x["estado"] == e)  # noqa: E731
    return _ok(mensaje="Operación exitosa.", data={"abiertos": cnt("abierto"), "cerrados": cnt("cerrado"), "respondidos": cnt("respondido"),
                                                     "respuesta_cliente": 0, "tickets": ts})


# ---------------------------------------------------------------- SMS, routers, monitoreo
def new_sms(d, op):
    cid = int(d["idcliente"])
    u = fila("SELECT movil FROM usuarios WHERE id=:i", i=cid)
    if not u:
        return _err("Cliente no encontrado")
    crud.guardar("smsmensajes", "id", 0, crud.completar("smsmensajes", {"user": cid, "enviado": datetime.now(), "ndestino": u["movil"] or "",
                                                                       "stado": "pendiente", "mensaje": d["mensaje"]}))
    return _ok(mensaje="SMS generado correctamente.")


def get_routers(d, op):
    i = int(d.get("id", -1))
    lista = filas("SELECT id, nodo nombre, ip, coordenadas, version, estado, modelo, serial FROM server" + ("" if i == -1 else " WHERE id=:i") + " ORDER BY id", i=i)
    return _ok(routers=lista)


def get_monitoreo(d, op):
    i = int(d.get("id", -1))
    lista = filas("SELECT id, nombre, equipo, ip, estado FROM emisores" + ("" if i == -1 else " WHERE id=:i") + " ORDER BY id", i=i)
    return _ok(equipos=lista)


# ---------------------------------------------------------------- ONU (InventaOLT)
def buscar_servicio_onu(d, op):
    from . import olt
    x = olt.candidatos(str(d.get("pppoe") or ""), str(d.get("cedula") or ""), str(d.get("nombre") or ""))
    return _ok(servicios=[{"idservicio": int(s["servicio_id"]), "idcliente": int(s["idcliente"]), "nombre": s["nombre"], "cedula": s["cedula"],
                           "estado": s["estado"], "pppuser": s["pppuser"], "plan": s["plan"], "direccion": s["direccion"]} for s in x])


def registrar_onu(d, op):
    from . import olt
    sid = int(d.get("idservicio") or 0)
    if not sid:
        x = olt.candidatos(str(d.get("pppoe") or ""), str(d.get("cedula") or ""), str(d.get("nombre") or ""))
        if len(x) != 1:
            return _err("No se encontró un único servicio para esa ONU" + (f" ({len(x)} coinciden: indica idservicio)" if x else ""))
        sid = int(x[0]["servicio_id"])
    r_ = olt.registrar(str(d["sn"]), sid, str(d.get("modo") or ""), op, "api")
    return _ok(mensaje="ONU registrada en InventaWISP.", **r_)


def quitar_onu(d, op):
    from . import olt
    sn = str(d["sn"]).strip().upper()
    with engine.begin() as c:
        n = c.execute(text("DELETE FROM iw_onu_vinculo WHERE sn=:s"), {"s": sn}).rowcount
        c.execute(text("UPDATE tblservicios SET onu_sn='' WHERE onu_sn=:s"), {"s": sn})
    olt._CACHE.clear()
    return _ok(mensaje="Vínculo quitado." if n else "La ONU no estaba vinculada.")


METODOS = {
    "BuscarServicioOnu": buscar_servicio_onu, "RegistrarOnu": registrar_onu, "QuitarOnu": quitar_onu,
    "GetInvoices": get_invoices, "GetInvoice": get_invoice, "CreateInvoice": create_invoice, "PromesaPago": promesa_pago,
    "PaidInvoice": paid_invoice, "DeleteInvoice": delete_invoice, "DeleteTransaccion": delete_transaccion, "ReportesPago": reportes_pago,
    "NewUser": new_user, "GetClientsDetails": get_clients_details, "UpdateUser": update_user, "ActiveService": active_service,
    "SuspendService": suspend_service, "NewPreRegistro": new_preregistro, "ListInstall": list_install, "NewTicket": new_ticket,
    "CloseTicket": close_ticket, "ListTicket": list_ticket, "NewSMS": new_sms, "GetRouters": get_routers, "GetMonitoreo": get_monitoreo,
}
