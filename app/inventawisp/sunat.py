"""Comprobantes electrónicos SUNAT (boleta/factura) en el formato JSON de Nubefact.

El payload replica el que hoy envía MikroWISP (tabla factura_electronica_peru.send_data).
Mientras `sunat_envio` no sea "activo", NO se envía nada: el comprobante se arma y se
guarda en iw_sunat_cola como simulación para comparar con lo que emite MikroWISP.
"""
import json
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import text

from .db import engine, fila, filas

IGV = Decimal("0.18")
AJUSTES = {
    "sunat_ruta": ("Ruta API (Nubefact / PSE)", ""),
    "sunat_token": ("Token API", ""),
    "sunat_serie_boleta": ("Serie boleta", "BPP1"),
    "sunat_serie_factura": ("Serie factura", "FPP1"),
    "sunat_envio": ("Envío: simulacion o activo", "simulacion"),
}


def _r2(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def preparar_tablas() -> None:
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_sunat_cola ("
            " id INT AUTO_INCREMENT PRIMARY KEY, factura_id INT NOT NULL, tipo TINYINT NOT NULL,"
            " payload LONGTEXT NOT NULL, estado VARCHAR(20) NOT NULL DEFAULT 'simulado', respuesta LONGTEXT,"
            " creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP, KEY (factura_id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))


def ajustes(ocultar_token: bool = True) -> dict:
    g = {r["clave"]: r["valor"] for r in filas("SELECT clave, valor FROM iw_ajustes WHERE clave LIKE 'sunat_%'")}
    a = {k: g.get(k, d) for k, (_, d) in AJUSTES.items()}
    if ocultar_token and a["sunat_token"]:
        a["sunat_token"] = "••••••" + a["sunat_token"][-4:]
    return a


def guardar_ajustes(valores: dict) -> None:
    with engine.begin() as c:
        for k in AJUSTES:
            v = str(valores.get(k, "")).strip()
            if k == "sunat_token" and (not v or v.startswith("••")):
                continue  # no se cambió
            if k == "sunat_envio":
                v = "simulacion"  # el envío real se habilita solo tras validar con Julio
            if k in valores:
                c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES (:k, :v)"), {"k": k, "v": v})


def armar(factura_id: int) -> dict:
    f = fila("SELECT f.*, u.nombre, u.cedula, u.direccion_principal, u.correo "
             "FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=factura_id)
    if not f:
        raise ValueError("Factura no encontrada")
    a = ajustes(ocultar_token=False)
    doc = re.sub(r"\D", "", f["cedula"] or "")
    razon, direccion = f["nombre"], f["direccion_principal"] or ""
    # Si el cliente ya recibió comprobantes, se usa el último documento/razón social emitido
    # (así se respetan los clientes que facturan a un RUC distinto de su DNI).
    previo = fila("SELECT ruc, razon FROM factura_electronica_peru WHERE idcliente=:c AND aceptada_por_sunat=1 "
                  "ORDER BY id DESC LIMIT 1", c=f["idcliente"])
    if previo and re.sub(r"\D", "", previo["ruc"] or ""):
        doc, razon = re.sub(r"\D", "", previo["ruc"]), previo["razon"] or razon
    es_factura = len(doc) == 11
    items, gravada, igv_total, total = [], Decimal("0"), Decimal("0"), Decimal("0")
    lineas = [x for x in filas("SELECT id, descripcion, cantidad FROM facturaitems WHERE idfactura=:i ORDER BY id",
                               i=factura_id) if Decimal(x["cantidad"]) > 0]
    # Si la factura total es menor que la suma de ítems, la diferencia es un descuento
    # (MikroWISP lo envía como `descuento` sin IGV sobre el primer ítem).
    falta = sum((Decimal(x["cantidad"]) for x in lineas), Decimal("0")) - Decimal(f["total"])
    for it in lineas:
        precio = Decimal(it["cantidad"])
        desc = min(max(falta, Decimal("0")), precio)
        falta -= desc
        valor = precio / (1 + IGV)
        neto = precio - desc
        sub = _r2(neto / (1 + IGV))
        igv = _r2(neto - sub)
        items.append({"unidad_de_medida": "ZZ", "codigo": f"F{factura_id}I{it['id']}",
                      "descripcion": (it["descripcion"] or "").strip() or "Servicio de internet", "cantidad": 1,
                      "valor_unitario": float(round(valor, 10)), "precio_unitario": f"{precio:.2f}",
                      "descuento": float(_r2(desc / (1 + IGV))) if desc else "", "subtotal": float(sub),
                      "tipo_de_igv": "1", "igv": float(igv), "total": float(neto), "anticipo_regularizacion": "false",
                      "anticipo_documento_serie": "", "anticipo_documento_numero": "", "codigo_producto_sunat": ""})
        gravada += sub
        igv_total += igv
        total += neto
    return {
        "operacion": "generar_comprobante",
        "tipo_de_comprobante": "1" if es_factura else "2",
        "serie": a["sunat_serie_factura"] if es_factura else a["sunat_serie_boleta"],
        "sunat_transaction": "1",
        "cliente_tipo_de_documento": "6" if es_factura else ("1" if len(doc) == 8 else "-"),
        "cliente_numero_de_documento": doc,
        "cliente_denominacion": razon,
        "cliente_direccion": direccion,
        "cliente_email": (f["correo"] or "").split(",")[0].strip(),
        "fecha_de_emision": (f["pago"] if f["pago"] and str(f["pago"]) > "1900" else date.today()).strftime("%d-%m-%Y"),
        "moneda": 1, "porcentaje_de_igv": "18.00",
        "total_gravada": float(gravada), "total_inafecta": "", "total_exonerada": "", "total_igv": float(igv_total),
        "total_gratuita": "", "total": float(total), "detraccion": "false",
        "enviar_automaticamente_a_la_sunat": "true", "enviar_automaticamente_al_cliente": True,
        "codigo_unico": f"IW{factura_id}",
        "items": items,
    }


def simular(factura_id: int) -> dict:
    p = armar(factura_id)
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_sunat_cola (factura_id, tipo, payload, estado) VALUES (:f, :t, :p, 'simulado')"),
                  {"f": factura_id, "t": int(p["tipo_de_comprobante"]), "p": json.dumps(p, ensure_ascii=False)})
    return p
