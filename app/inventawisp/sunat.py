"""Comprobantes electrónicos SUNAT (boleta/factura) en el formato JSON de Nubefact.

El payload replica el que hoy envía MikroWISP (tabla factura_electronica_peru.send_data).
Mientras `sunat_envio` no sea "activo", NO se envía nada: el comprobante se arma y se
guarda en iw_sunat_cola como simulación para comparar con lo que emite MikroWISP.
"""
import json
import re
import urllib.error
import urllib.request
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
    "sunat_codigo_producto": ("Código de producto", "81112100"),
    "sunat_amazonia": ("Ley de la Amazonía Nº 27037", "off"),
    "sunat_envio": ("", "simulacion"),
}


def _r2(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def preparar_tablas() -> None:
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_sunat_cola ("
            " id INT AUTO_INCREMENT PRIMARY KEY, factura_id INT NOT NULL, tipo TINYINT NOT NULL,"
            " serie VARCHAR(4) NULL, numero INT NULL, payload LONGTEXT NOT NULL, estado VARCHAR(20) NOT NULL DEFAULT 'simulado', respuesta LONGTEXT,"
            " creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP, KEY (factura_id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))
        for col in ("serie VARCHAR(4) NULL", "numero INT NULL"):
            c.execute(text(f"ALTER TABLE iw_sunat_cola ADD COLUMN IF NOT EXISTS {col}"))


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
                continue  # el modo se cambia solo con los botones Simulación / Producción (cambiar_modo)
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
    # Ley de la Amazonía: el servicio va EXONERADO de IGV (tipo_de_igv 8); el precio ya no incluye impuesto
    amaz = a.get("sunat_amazonia") == "on"
    tasa = Decimal("0") if amaz else IGV
    cod = (a.get("sunat_codigo_producto") or "81112100").strip()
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
        valor = precio / (1 + tasa)
        neto = precio - desc
        sub = _r2(neto / (1 + tasa))
        igv = _r2(neto - sub)
        items.append({"unidad_de_medida": "ZZ", "codigo": f"F{factura_id}I{it['id']}",
                      "descripcion": (it["descripcion"] or "").strip() or "Servicio de internet", "cantidad": 1,
                      "valor_unitario": float(round(valor, 10)), "precio_unitario": f"{precio:.2f}",
                      "descuento": float(_r2(desc / (1 + tasa))) if desc else "", "subtotal": float(sub),
                      "tipo_de_igv": "8" if amaz else "1", "igv": float(igv), "total": float(neto), "anticipo_regularizacion": "false",
                      "anticipo_documento_serie": "", "anticipo_documento_numero": "", "codigo_producto_sunat": cod})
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
        # como MikroWISP: la fecha de emisión es el día en que se envía (no la fecha del pago)
        "fecha_de_emision": date.today().strftime("%d-%m-%Y"),
        "moneda": 1, "porcentaje_de_igv": "18.00",
        "total_gravada": "" if amaz else float(gravada), "total_inafecta": "", "total_exonerada": float(gravada) if amaz else "",
        "total_igv": float(igv_total),
        "total_gratuita": "", "total": float(total), "detraccion": "false",
        "enviar_automaticamente_a_la_sunat": "true",
        # el comprobante NO lo envía Nubefact al cliente: lo envía Inventa ISP por su correo, como hoy MikroWISP
        "enviar_automaticamente_al_cliente": False,
        "codigo_unico": f"IW{factura_id}",
        "items": items,
    }


def simular(factura_id: int) -> dict:
    p = armar(factura_id)
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_sunat_cola (factura_id, tipo, payload, estado) VALUES (:f, :t, :p, 'simulado')"),
                  {"f": factura_id, "t": int(p["tipo_de_comprobante"]), "p": json.dumps(p, ensure_ascii=False)})
    return p


# ---------------------------------------------------------------- API Nubefact (manual JSON v3.1)
# Todas las operaciones son POST a la RUTA de la cuenta con el TOKEN en la cabecera Authorization.
#   generar_comprobante · consultar_comprobante · generar_anulacion · consultar_anulacion
TIPOS = {1: "Factura", 2: "Boleta", 3: "Nota de crédito", 4: "Nota de débito"}
ERRORES = {10: "Token incorrecto o eliminado", 11: "La ruta (URL) no es correcta o no existe",
           12: "La cabecera no tiene un Content-Type correcto", 20: "El archivo no cumple con el formato establecido",
           21: "No se pudo completar la operación", 22: "Documento enviado fuera del plazo permitido",
           23: "Este documento ya existe en Nubefact", 24: "El documento no existe o no fue enviado a Nubefact",
           40: "Error interno desconocido de Nubefact", 50: "La cuenta Nubefact está suspendida",
           51: "La cuenta Nubefact está suspendida por falta de pago"}


class ErrorNubefact(Exception):
    def __init__(self, codigo, mensaje):
        super().__init__(mensaje)
        self.codigo = codigo


def _post(cuerpo: dict) -> dict:
    a = ajustes(ocultar_token=False)
    ruta, token = (a["sunat_ruta"] or "").strip(), (a["sunat_token"] or "").strip()
    if not ruta.startswith("http") or not token:
        raise ErrorNubefact(0, "Faltan la Ruta y el Token de Nubefact (Facturación Electrónica > Ajustes)")
    rq = urllib.request.Request(ruta, data=json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"), method="POST",
                                headers={"Authorization": f'Token token="{token}"', "Content-Type": "application/json",
                                         "Accept": "application/json", "User-Agent": "InventaWISP"})
    try:
        with urllib.request.urlopen(rq, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            raise ErrorNubefact(e.code, f"Nubefact respondió HTTP {e.code}") from None
    except Exception as e:  # noqa: BLE001
        raise ErrorNubefact(-1, f"No se pudo conectar con Nubefact ({e.__class__.__name__})") from None
    if d.get("errors"):
        c = int(d.get("codigo") or 0)
        raise ErrorNubefact(c, f"{ERRORES.get(c, 'Error')} — {d['errors']}" if c else str(d["errors"]))
    return d


def siguiente_numero(serie: str) -> int:
    """Correlativo siguiente de la serie: el mayor entre lo emitido por MikroWISP y por Inventa ISP, + 1."""
    mx = 0
    for x in filas("SELECT data FROM factura_electronica_peru WHERE data LIKE :s", s=f'%"{serie}"%'):
        m = re.search(r's:5:"serie";s:\d+:"' + re.escape(serie) + r'";s:6:"numero";i:(\d+)', x["data"] or "")
        if m:
            mx = max(mx, int(m.group(1)))
    r = fila("SELECT MAX(numero) m FROM iw_sunat_cola WHERE serie=:s", s=serie)
    return max(mx, int((r or {}).get("m") or 0)) + 1


def cambiar_modo(modo: str) -> str:
    """Simulación: arma y guarda el comprobante sin enviarlo. Producción: lo envía a Nubefact/SUNAT."""
    a = ajustes(ocultar_token=False)
    if modo == "activo" and not (a["sunat_ruta"].strip() and a["sunat_token"].strip()):
        raise ValueError("Para pasar a Producción primero guarda la Ruta y el Token de Nubefact")
    if modo not in ("simulacion", "activo"):
        raise ValueError("Modo no válido")
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('sunat_envio', :v)"), {"v": modo})
    return modo


def enviar(factura_id: int) -> dict:
    """Emite el comprobante. Mientras el envío esté en simulación solo se arma y guarda en la cola."""
    if ajustes()["sunat_envio"] != "activo":
        return {"estado": "simulacion", "payload": simular(factura_id)}
    p = armar(factura_id)
    p["numero"] = siguiente_numero(p["serie"])
    resp = _post(p)
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_sunat_cola (factura_id, tipo, serie, numero, payload, estado, respuesta) "
                       "VALUES (:f, :t, :s, :n, :p, :e, :r)"),
                  {"f": factura_id, "t": int(p["tipo_de_comprobante"]), "s": p["serie"], "n": p["numero"],
                   "p": json.dumps(p, ensure_ascii=False), "e": "aceptado" if resp.get("aceptada_por_sunat") else "enviado",
                   "r": json.dumps(resp, ensure_ascii=False)})
    return {"estado": "enviado", "respuesta": resp}


def consultar(tipo: int, serie: str, numero: int) -> dict:
    return _post({"operacion": "consultar_comprobante", "tipo_de_comprobante": int(tipo), "serie": serie, "numero": int(numero)})


def anular(tipo: int, serie: str, numero: int, motivo: str) -> dict:
    """Comunicación de baja. Solo con envío activo (es una operación que no se puede deshacer en SUNAT)."""
    if ajustes()["sunat_envio"] != "activo":
        raise ErrorNubefact(0, "Envío en simulación: la anulación no se envía a SUNAT")
    return _post({"operacion": "generar_anulacion", "tipo_de_comprobante": int(tipo), "serie": serie,
                  "numero": int(numero), "motivo": (motivo or "ERROR DEL SISTEMA")[:100]})


def consultar_anulacion(tipo: int, serie: str, numero: int) -> dict:
    return _post({"operacion": "consultar_anulacion", "tipo_de_comprobante": int(tipo), "serie": serie, "numero": int(numero)})


def probar() -> dict:
    """Prueba la Ruta y el Token con una consulta (no emite nada). Un 24 (documento no existe) también
    confirma que la autenticación funciona."""
    a = ajustes()
    serie = a["sunat_serie_boleta"]
    try:
        d = consultar(2, serie, max(siguiente_numero(serie) - 1, 1))
        return {"estado": "ok", "salida": f"Conexión correcta. {d.get('sunat_description') or 'Consulta respondida'}"}
    except ErrorNubefact as e:
        if e.codigo == 24:
            return {"estado": "ok", "salida": "Conexión correcta: la Ruta y el Token son válidos (el documento consultado no existe en esta cuenta)"}
        return {"estado": "error", "salida": str(e)}
