"""Recaudación BCP: generar el CREP de deudas y aplicar el archivo de pagos.

Tomado del Procesador de Pagos 6.1.8 (solo CrepGenerator, CollectionParser y la regla de
mora); el resto de ese sistema (roles, colas, conectores de otros bancos, auditoría
propia, actualizaciones) no se usa porque InventaWISP escribe directo en la base.
"""
import hashlib
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from . import pagos
from .db import engine, filas, fila

ORIGENES = {"PZ": "Agente BCP", "CJ": "Cajero automático", "BM": "Banca móvil", "IK": "Internet",
            "GV": "IVR", "FI": "Ventanilla", "TN": "Telecrédito", "YP": "Yape"}

AJUSTES = {  # clave: (etiqueta, valor por defecto)
    "bcp_cuenta": ("Cuenta recaudadora (sucursal-cuenta, ej. 305-2209838-0-02)", ""),
    "bcp_empresa": ("Nombre de la empresa (máx. 40)", "INVENTA TELECOMUNICACIONES EIRL"),
    "bcp_servicio": ("Código de servicio BCP (6)", ""),
    "bcp_mora": ("Mora fija para meses anteriores (S/)", "2.5"),
    "bcp_tipo": ("Tipo de archivo: R = reemplazo, A = actualización", "R"),
}


class ErrorBCP(Exception):
    pass


# ---------------------------------------------------------------- tablas propias
def preparar_tablas() -> None:
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_ajustes (clave VARCHAR(60) PRIMARY KEY, valor TEXT NOT NULL)"
            " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_bcp_lote ("
            " id INT AUTO_INCREMENT PRIMARY KEY, archivo VARCHAR(200) NOT NULL, sha256 CHAR(64) NOT NULL,"
            " formato VARCHAR(20) NOT NULL, registros INT NOT NULL, total DECIMAL(12,2) NOT NULL,"
            " estado VARCHAR(20) NOT NULL DEFAULT 'validado', errores TEXT,"
            " subido_por INT NOT NULL, subido TIMESTAMP DEFAULT CURRENT_TIMESTAMP, aplicado DATETIME NULL,"
            " UNIQUE KEY (sha256)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_bcp_item ("
            " id INT AUTO_INCREMENT PRIMARY KEY, lote_id INT NOT NULL, fila INT NOT NULL,"
            " codigo_cliente VARCHAR(20) NOT NULL, factura_id INT NOT NULL, pagado DATETIME NOT NULL,"
            " operacion VARCHAR(20) NOT NULL, monto DECIMAL(12,2) NOT NULL, origen VARCHAR(40) NOT NULL,"
            " clave CHAR(64) NOT NULL, estado VARCHAR(20) NOT NULL DEFAULT 'pendiente', detalle VARCHAR(300),"
            " UNIQUE KEY (clave), KEY (lote_id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))


def ajustes() -> dict:
    guardados = {r["clave"]: r["valor"] for r in filas("SELECT clave, valor FROM iw_ajustes WHERE clave LIKE 'bcp_%'")}
    return {k: guardados.get(k, d) for k, (_, d) in AJUSTES.items()}


def guardar_ajustes(valores: dict) -> None:
    with engine.begin() as c:
        for k in AJUSTES:
            if k in valores:
                c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES (:k, :v)"),
                          {"k": k, "v": str(valores[k]).strip()})


# ---------------------------------------------------------------- CREP de deudas
def _limpio(v: str) -> str:
    v = unicodedata.normalize("NFKD", (v or "").strip().upper()).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9*\-./ #()+&]", "", v)


def _txt(v: str, n: int) -> str:
    return _limpio(v)[:n].ljust(n)


def _cent(v) -> int:
    return int((Decimal(str(v or 0)) * 100).quantize(Decimal("1")))


def deudas() -> list[dict]:
    """Facturas sin pagar de clientes no retirados, listas para el CREP."""
    mora = Decimal(ajustes()["bcp_mora"] or "0")
    actual = date.today().strftime("%Y%m")
    out = []
    for f in filas(
        "SELECT f.id, f.emitido, f.vencimiento, f.total, u.cedula, u.nombre FROM facturas f "
        "JOIN usuarios u ON u.id=f.idcliente WHERE f.estado='No pagado' AND u.estado<>'RETIRADO' "
        "AND f.total > 0 ORDER BY f.id"):
        if not f["emitido"] or not f["vencimiento"] or not (f["cedula"] or "").strip():
            continue
        out.append({
            "codigo": re.sub(r"\D", "", f["cedula"]), "nombre": f["nombre"], "factura": f["id"],
            "emitido": f["emitido"], "vence": f["vencimiento"], "monto": Decimal(f["total"]),
            "mora": mora if f["emitido"].strftime("%Y%m") < actual else Decimal("0"),
        })
    return out


def generar_crep(filas_crep: list[dict]) -> tuple[str, dict]:
    a = ajustes()
    cuenta = re.sub(r"\D", "", a["bcp_cuenta"])
    if len(cuenta) < 10:
        raise ErrorBCP("Configura la cuenta recaudadora (sucursal y cuenta, ej. 305-2209838-0-02).")
    if not a["bcp_empresa"].strip():
        raise ErrorBCP("Configura el nombre de la empresa.")
    if not filas_crep:
        raise ErrorBCP("No hay deudas para generar.")
    suc, cta = cuenta[:3], cuenta[3:10]
    tipo = "A" if a["bcp_tipo"] == "A" else "R"
    largo = 250 if tipo == "A" else 249
    detalles, total, total_mora = [], 0, 0
    for n, r in enumerate(filas_crep, 1):
        cupon, cargo = _cent(r["monto"]), _cent(r["mora"])
        linea = ("DD" + suc + "0" + cta + r["codigo"][:14].rjust(14, "0") + _txt(r["nombre"], 40)
                 + _txt(str(r["factura"]), 30) + r["emitido"].strftime("%Y%m%d") + r["vence"].strftime("%Y%m%d")
                 + str(cupon).rjust(15, "0") + str(cargo).rjust(15, "0") + "0" * 9)
        if tipo == "A":
            linea += "A"
        linea += " " * 97
        if len(linea) != largo:
            raise ErrorBCP(f"Fila {n}: longitud {len(linea)}, se esperaba {largo}.")
        detalles.append(linea)
        total += cupon
        total_mora += cargo
    cab = ("CC" + suc + "0" + cta + "C" + _txt(a["bcp_empresa"], 40) + date.today().strftime("%Y%m%d")
           + str(len(detalles)).rjust(9, "0") + str(total).rjust(15, "0") + tipo + _txt(a["bcp_servicio"], 6)
           + " " * 157)
    if len(cab) != 250:
        raise ErrorBCP("La cabecera no tiene 250 posiciones.")
    contenido = "\r\n".join([cab] + detalles)
    return contenido, {"registros": len(detalles), "total": Decimal(total) / 100, "mora": Decimal(total_mora) / 100,
                       "sha256": hashlib.sha256(contenido.encode()).hexdigest()}


# ---------------------------------------------------------------- archivo de pagos
def leer_pagos(contenido: bytes) -> dict:
    if b"\0" in contenido:
        raise ErrorBCP("El archivo no es de texto.")
    lineas = [l for l in re.split(r"\r\n|\n|\r", contenido.decode("latin-1")) if l != ""]
    if len(lineas) < 2:
        raise ErrorBCP("El archivo no tiene detalles.")
    cab = lineas.pop(0)
    largo = len(cab)
    if not cab.startswith("CC") or largo not in (208, 250):
        raise ErrorBCP("Cabecera inválida: se espera CDPG de 208 o CREP de 250 posiciones.")
    dec_n, dec_total = int(cab[22:31]), int(cab[31:46])
    items, errores, vistos, suma = [], [], set(), 0
    for i, l in enumerate(lineas, 2):
        if len(l) != largo or not l.startswith("DD"):
            errores.append(f"Fila {i}: detalle inválido o distinto de {largo} posiciones")
            continue
        cliente = l[13:27].lstrip("0")
        if len(cliente) <= 7:
            cliente = "0" + cliente
        factura, fch, monto, oper, origen, hora = (l[27:57].strip(), l[57:65], l[103:118], l[124:130].strip(),
                                                   l[152:154], l[168:174])
        if not (factura.isdigit() and fch.isdigit() and hora.isdigit() and monto.isdigit() and oper):
            errores.append(f"Fila {i}: campos obligatorios inválidos")
            continue
        try:
            pagado = datetime.strptime(fch + hora, "%Y%m%d%H%M%S")
        except ValueError:
            errores.append(f"Fila {i}: fecha u hora inválida")
            continue
        cent = int(monto)
        if cent <= 0:
            errores.append(f"Fila {i}: monto no positivo")
            continue
        clave = hashlib.sha256(f"{oper}|{int(factura)}|{cliente}|{fch}{hora}|{cent}".encode()).hexdigest()
        if clave in vistos:
            errores.append(f"Fila {i}: duplicada")
            continue
        vistos.add(clave)
        suma += cent
        items.append({"fila": i, "codigo_cliente": cliente, "factura_id": int(factura), "pagado": pagado,
                      "operacion": oper, "monto": Decimal(cent) / 100,
                      "origen": ORIGENES.get(origen, f"Desconocido ({origen})"), "clave": clave})
    if dec_n != len(lineas):
        errores.append(f"La cabecera declara {dec_n} registros y hay {len(lineas)}")
    if dec_total != suma:
        errores.append("El total de la cabecera no coincide con los detalles")
    return {"formato": "CDPG_208" if largo == 208 else "CREP_250", "items": items, "errores": errores,
            "total": Decimal(suma) / 100}


def guardar_lote(nombre: str, contenido: bytes, operador_id: int) -> int:
    sha = hashlib.sha256(contenido).hexdigest()
    previo = fila("SELECT id FROM iw_bcp_lote WHERE sha256=:s", s=sha)
    if previo:
        raise ErrorBCP(f"Este archivo ya fue subido (lote {previo['id']}).")
    r = leer_pagos(contenido)
    with engine.begin() as c:
        lote = c.execute(text(
            "INSERT INTO iw_bcp_lote (archivo, sha256, formato, registros, total, errores, subido_por) "
            "VALUES (:a, :s, :f, :n, :t, :e, :o)"),
            {"a": nombre[:200], "s": sha, "f": r["formato"], "n": len(r["items"]), "t": r["total"],
             "e": "\n".join(r["errores"]), "o": operador_id}).lastrowid
        for it in r["items"]:
            ya = c.execute(text("SELECT lote_id FROM iw_bcp_item WHERE clave=:k"), {"k": it["clave"]}).scalar()
            c.execute(text(
                "INSERT INTO iw_bcp_item (lote_id, fila, codigo_cliente, factura_id, pagado, operacion, monto, origen,"
                " clave, estado, detalle) VALUES (:l, :fi, :cc, :fa, :p, :op, :m, :o, :k, :e, :d)"),
                {"l": lote, "fi": it["fila"], "cc": it["codigo_cliente"], "fa": it["factura_id"], "p": it["pagado"],
                 "op": it["operacion"], "m": it["monto"], "o": it["origen"],
                 "k": it["clave"] if not ya else f"dup-{lote}-{it['fila']}-{it['clave'][:40]}",
                 "e": "duplicado" if ya else "pendiente",
                 "d": f"Ya venía en el lote {ya}" if ya else None})
    return lote


def revisar(lote_id: int) -> list[dict]:
    """Compara cada pago del lote con la factura en la base, sin escribir nada."""
    items = filas("SELECT * FROM iw_bcp_item WHERE lote_id=:l ORDER BY fila", l=lote_id)
    for it in items:
        f = fila("SELECT f.id, f.estado, f.total, f.idcliente, u.nombre, u.cedula FROM facturas f "
                 "JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=it["factura_id"])
        it["factura"] = f
        if it["estado"] != "pendiente":
            it["resultado"] = it["estado"]
            continue
        if not f:
            it["resultado"], it["motivo"] = "observado", "La factura no existe"
        elif re.sub(r"\D", "", f["cedula"] or "").lstrip("0") != it["codigo_cliente"].lstrip("0"):
            it["resultado"], it["motivo"] = "observado", "El código de cliente no coincide con el DNI/RUC de la factura"
        elif f["estado"] != "No pagado":
            it["resultado"], it["motivo"] = "ya_pagada", f"La factura ya está {f['estado']}"
        elif Decimal(it["monto"]) < Decimal(f["total"]):
            it["resultado"], it["motivo"] = "observado", f"Pagó {it['monto']} y la factura es {f['total']}"
        else:
            it["resultado"] = "listo"
            exceso = Decimal(it["monto"]) - Decimal(f["total"])
            it["motivo"] = f"Exceso de S/ {exceso:.2f} (mora)" if exceso > 0 else ""
    return items


def aplicar(lote_id: int, operador_id: int) -> dict:
    res = {"pagados": 0, "ya_pagadas": 0, "observados": 0, "monto": Decimal("0")}
    for it in revisar(lote_id):
        if it["estado"] != "pendiente":
            continue
        if it["resultado"] == "listo":
            try:
                pagos.registrar(int(it["factura"]["idcliente"]), [it["factura_id"]], "BCP", it["operacion"],
                                it["pagado"], operador_id)
                estado, detalle = "pagado", it.get("motivo") or None
                res["pagados"] += 1
                res["monto"] += Decimal(it["monto"])
            except pagos.ErrorPago as e:
                estado, detalle = "observado", str(e)
                res["observados"] += 1
        elif it["resultado"] == "ya_pagada":
            estado, detalle = "ya_pagada", it["motivo"]
            res["ya_pagadas"] += 1
        else:
            estado, detalle = "observado", it["motivo"]
            res["observados"] += 1
        with engine.begin() as c:
            c.execute(text("UPDATE iw_bcp_item SET estado=:e, detalle=:d WHERE id=:i"),
                      {"e": estado, "d": detalle, "i": it["id"]})
    with engine.begin() as c:
        c.execute(text("UPDATE iw_bcp_lote SET estado='aplicado', aplicado=NOW() WHERE id=:i"), {"i": lote_id})
    return res
