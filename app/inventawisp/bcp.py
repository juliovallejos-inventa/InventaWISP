"""Recaudación BCP: generar el CREP de deudas y aplicar el archivo de pagos.

Tomado del Procesador de Pagos 6.1.8 (solo CrepGenerator, CollectionParser y la regla de
mora); el resto de ese sistema (roles, colas, conectores de otros bancos, auditoría
propia, actualizaciones) no se usa porque Inventa ISP escribe directo en la base.
"""
import hashlib
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from . import pagos
from .db import engine, filas, fila, valor

ORIGENES = {"PZ": "Agente BCP", "CJ": "Cajero automático", "BM": "Banca móvil", "IK": "Internet",
            "GV": "IVR", "FI": "Ventanilla", "TN": "Telecrédito", "YP": "Yape"}

AJUSTES = {  # clave: (etiqueta, valor por defecto)
    "bcp_cuenta": ("Cuenta de Afiliado (sucursal-cuenta)", ""),
    "bcp_empresa": ("Empresa (máx. 40)", ""),
    "bcp_servicio": ("Cod. Servicio BCP (6)", ""),
    "bcp_mora": ("Mora fija para meses anteriores (S/)", ""),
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
        for sql in ("ALTER TABLE iw_bcp_lote ADD COLUMN IF NOT EXISTS contenido MEDIUMBLOB NULL",
                    "ALTER TABLE iw_bcp_lote ADD COLUMN IF NOT EXISTS banco VARCHAR(20) NOT NULL DEFAULT 'BCP'",
                    "ALTER TABLE iw_bcp_item ADD COLUMN IF NOT EXISTS exceso DECIMAL(12,2) NOT NULL DEFAULT 0",
                    "ALTER TABLE iw_bcp_item ADD COLUMN IF NOT EXISTS respuesta MEDIUMTEXT NULL",
                    "ALTER TABLE iw_bcp_item ADD COLUMN IF NOT EXISTS editado TINYINT NOT NULL DEFAULT 0",
                    "ALTER TABLE iw_bcp_item ADD COLUMN IF NOT EXISTS original TEXT NULL",
                    "ALTER TABLE iw_bcp_item ADD COLUMN IF NOT EXISTS procesado DATETIME NULL",
                    "ALTER TABLE iw_bcp_item ADD COLUMN IF NOT EXISTS operador INT NULL",
                    "ALTER TABLE iw_bcp_item ADD KEY IF NOT EXISTS iw_bcp_pagado (pagado)",
                    "CREATE TABLE IF NOT EXISTS iw_bcp_crep (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(60) NOT NULL,"
                    " registros INT NOT NULL, total DECIMAL(12,2) NOT NULL, mora DECIMAL(12,2) NOT NULL, sha256 CHAR(64) NOT NULL,"
                    " contenido MEDIUMBLOB NOT NULL, operador INT NOT NULL, creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
                    " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4",
                    # estados de la versión anterior -> los nuevos
                    "UPDATE iw_bcp_item SET estado='exito' WHERE estado='pagado'",
                    "UPDATE iw_bcp_item SET estado='ya_procesado' WHERE estado='ya_pagada'",
                    "UPDATE iw_bcp_item SET estado='err_duplicada' WHERE estado='duplicado'",
                    "UPDATE iw_bcp_item SET estado='err_otro' WHERE estado='observado'",
                    "UPDATE iw_bcp_lote SET estado='listo' WHERE estado='validado'",
                    "UPDATE iw_bcp_lote SET estado='completado' WHERE estado='aplicado'"):
            try:
                c.execute(text(sql))
            except Exception:  # noqa: BLE001
                pass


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
    """Igual que el Procesador actual: mayúsculas y se QUITAN las letras con tilde o Ñ (ACUÑA -> ACUA), como acepta el BCP."""
    return re.sub(r"[^A-Z0-9*\-./ #()+&]", "", (v or "").strip().upper())


def _txt(v: str, n: int) -> str:
    return _limpio(v)[:n].ljust(n)


def _cent(v) -> int:
    return int((Decimal(str(v or 0)) * 100).quantize(Decimal("1")))


# estados de factura como en MikroWISP (por defecto: No pagadas)
ESTADOS_FACTURA = [("", "No pagadas"), ("vencidas", "Vencidas"), ("pagadas", "Pagadas"), ("anuladas", "Anuladas"), ("todas", "Cualquiera")]
COND_ESTADO = {"": "f.estado='No pagado'", "vencidas": "f.estado='No pagado' AND f.vencimiento < CURDATE()",
               "pagadas": "f.estado='pagado'", "anuladas": "f.estado='anulado'", "todas": "1=1"}


def deudas(router: int = 0, estado: str = "") -> list[dict]:
    """Facturas sin pagar (todo el historial, también de clientes retirados, igual que el Procesador), listas para el CREP."""
    mora = Decimal(ajustes()["bcp_mora"] or "0")
    actual = date.today().strftime("%Y%m")
    out = []
    extra, p = "", {}
    if router:
        extra += " AND EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.nodo=:r)"
        p["r"] = router
    extra += " AND " + COND_ESTADO.get(estado, COND_ESTADO[""])
    for f in filas(
        "SELECT f.id, f.emitido, f.vencimiento, f.total, u.cedula, u.nombre FROM facturas f "
        "JOIN usuarios u ON u.id=f.idcliente WHERE f.total > 0" + extra + " ORDER BY f.id DESC", **p):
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
        raise ErrorBCP("Configura la cuenta recaudadora (sucursal y cuenta, ej. 000-0000000-0-00).")
    if not a["bcp_empresa"].strip():
        raise ErrorBCP("Configura el nombre de la empresa.")
    if not re.fullmatch(r"\d{6}", a["bcp_servicio"].strip() or ""):
        raise ErrorBCP("Configura el código de servicio BCP (6 dígitos).")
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
            "INSERT INTO iw_bcp_lote (archivo, sha256, formato, registros, total, errores, subido_por, contenido, estado) "
            "VALUES (:a, :s, :f, :n, :t, :e, :o, :c, 'listo')"),
            {"a": nombre[:200], "s": sha, "f": r["formato"], "n": len(r["items"]), "t": r["total"],
             "e": "\n".join(r["errores"]), "o": operador_id, "c": contenido}).lastrowid
        for it in r["items"]:
            ya = c.execute(text("SELECT lote_id FROM iw_bcp_item WHERE clave=:k"), {"k": it["clave"]}).scalar()
            c.execute(text(
                "INSERT INTO iw_bcp_item (lote_id, fila, codigo_cliente, factura_id, pagado, operacion, monto, origen,"
                " clave, estado, detalle) VALUES (:l, :fi, :cc, :fa, :p, :op, :m, :o, :k, :e, :d)"),
                {"l": lote, "fi": it["fila"], "cc": it["codigo_cliente"], "fa": it["factura_id"], "p": it["pagado"],
                 "op": it["operacion"], "m": it["monto"], "o": it["origen"],
                 "k": it["clave"] if not ya else f"dup-{lote}-{it['fila']}-{it['clave'][:40]}",
                 "e": "pendiente",
                 "d": f"Pendiente de envío · misma operación también en el lote {ya}" if ya else None})
    validar_lotes([lote])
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


# ---------------------------------------------------------------- validar y procesar (Pagos BCP › Validar cobros)
ESTADOS = {
    "pendiente": "Pendiente", "exito": "Éxito", "ya_procesado": "Ya procesado", "err_duplicada": "Error: transacción duplicada",
    "err_factura": "Error: factura inexistente/pagada", "err_monto": "Error: monto insuficiente", "err_otro": "Otros errores",
}
MSG_YA = "Factura confirmada como pagada en MikroWisp; no se realizó un nuevo envío."


def _factura(fid: int):
    return fila("SELECT f.id, f.legal, f.idcliente, f.emitido, f.vencimiento, f.total, f.estado, f.cobrado, f.forma, f.pago, "
                "u.nombre, u.cedula, u.estado estado_cliente FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=fid)


def factura_json(fid: int) -> dict:
    import json
    f = _factura(fid)
    if not f:
        return {}
    return json.loads(json.dumps(f, default=str))


def _mismo_cliente(f, codigo: str) -> bool:
    return re.sub(r"\D", "", f["cedula"] or "").lstrip("0") == re.sub(r"\D", "", codigo or "").lstrip("0")


def _evaluar(it: dict):
    """Estado que tendría el registro sin pagar nada: (estado, mensaje, factura) o None si se puede pagar."""
    f = _factura(int(it["factura_id"]))
    if not f:
        return "err_factura", f"La factura {it['factura_id']} no existe", None
    if not _mismo_cliente(f, it["codigo_cliente"]):
        return "err_otro", f"El código {it['codigo_cliente']} no coincide con el DNI/RUC del cliente de la factura ({f['cedula']})", f
    o = fila("SELECT id, nfactura FROM operaciones WHERE transaccion=:t AND forma_pago LIKE 'BCP%' ORDER BY id LIMIT 1", t=it["operacion"])
    if o:
        if int(o["nfactura"] or 0) == int(it["factura_id"]):
            return "ya_procesado", MSG_YA, f
        return "err_duplicada", f"El Nº de transacción ({it['operacion']}) ya fue registrado en la factura {int(o['nfactura'])}", f
    if f["estado"] == "pagado":
        return "ya_procesado", MSG_YA, f
    if f["estado"] != "No pagado":
        return "err_factura", f"La factura está {f['estado']}", f
    if Decimal(it["monto"]) < Decimal(f["total"]):
        return "err_monto", f"Monto insuficiente: pagó S/ {Decimal(it['monto']):.2f} y la factura es S/ {Decimal(f['total']):.2f}", f
    return None


def _guardar_item(iid: int, **d):
    import json
    if "respuesta" in d and not isinstance(d["respuesta"], str):
        d["respuesta"] = json.dumps(d["respuesta"], default=str, ensure_ascii=False)
    with engine.begin() as c:
        c.execute(text("UPDATE iw_bcp_item SET " + ", ".join(f"{k}=:{k}" for k in d) + " WHERE id=:id"), {**d, "id": iid})


def _estado_lotes(lotes):
    with engine.begin() as c:
        for lid in lotes:
            n = c.execute(text("SELECT COUNT(*) FROM iw_bcp_item WHERE lote_id=:l AND estado='pendiente'"), {"l": lid}).scalar()
            hechos = c.execute(text("SELECT COUNT(*) FROM iw_bcp_item WHERE lote_id=:l AND estado<>'pendiente'"), {"l": lid}).scalar()
            est = "completado" if not n else ("en_proceso" if hechos and c.execute(text(
                "SELECT COUNT(*) FROM iw_bcp_item WHERE lote_id=:l AND procesado IS NOT NULL"), {"l": lid}).scalar() else "listo")
            c.execute(text("UPDATE iw_bcp_lote SET estado=:e, aplicado=IF(:e='completado', COALESCE(aplicado, NOW()), aplicado) WHERE id=:l"),
                      {"e": est, "l": lid})


def validar_lotes(lotes: list[int]) -> dict:
    """«Revalidar todo en MikroWisp»: marca como ya procesados los pagos cuya factura ya está pagada. No registra pagos."""
    n = 0
    for it in filas("SELECT * FROM iw_bcp_item WHERE lote_id IN :l AND estado='pendiente'".replace(":l", "(" + ",".join(str(int(x)) for x in lotes) + ")")):
        r = _evaluar(it)
        if r and r[0] == "ya_procesado":
            _guardar_item(it["id"], estado="ya_procesado", detalle=r[1], respuesta={"invoice_validation": factura_json(int(it["factura_id"]))})
            n += 1
    _estado_lotes(lotes)
    return {"ya_procesados": n}


def procesar_item(iid: int, operador_id: int) -> dict:
    """Registra el pago de un registro (como «Enviar» del Procesador, pero directo en la base)."""
    it = fila("SELECT * FROM iw_bcp_item WHERE id=:i", i=iid)
    if not it:
        raise ErrorBCP("Registro no encontrado")
    if it["estado"] in ("exito", "ya_procesado"):
        return item_dict(iid)
    r = _evaluar(it)
    ahora = datetime.now()
    if r:
        estado, msg, f = r
        _guardar_item(iid, estado=estado, detalle=msg, procesado=ahora, operador=operador_id,
                      respuesta={"invoice_validation": factura_json(int(it["factura_id"])) if f else None, "mensaje": msg})
    else:
        f = _factura(int(it["factura_id"]))
        try:
            pagos.registrar(int(f["idcliente"]), [int(it["factura_id"])], "BCP", it["operacion"], it["pagado"], operador_id)
            _activar_si_corresponde(int(f["idcliente"]), operador_id)
            exceso = Decimal(it["monto"]) - Decimal(f["total"])
            _guardar_item(iid, estado="exito", detalle="Pago registrado correctamente.", exceso=exceso, procesado=ahora,
                          operador=operador_id, respuesta={"invoice_validation": factura_json(int(it["factura_id"])),
                                                           "mensaje": "Pago registrado correctamente."})
            from . import crud
            crud.log(int(f["idcliente"]), operador_id, f"Pago BCP registrado - Factura {int(it['factura_id'])} - Operación {it['operacion']}"
                     + (f" - Exceso S/ {exceso:.2f}" if exceso > 0 else ""))
        except pagos.ErrorPago as e:
            _guardar_item(iid, estado="err_otro", detalle=str(e), procesado=ahora, operador=operador_id, respuesta={"mensaje": str(e)})
    _estado_lotes([int(it["lote_id"])])
    return item_dict(iid)


def _activar_si_corresponde(cid: int, operador_id: int) -> None:
    """Como el pago de MikroWISP: si el cliente estaba suspendido y ya no debe nada, se activa (y se aplica en el MikroTik si está habilitado)."""
    from . import crud
    with engine.begin() as c:
        if c.execute(text("SELECT COUNT(*) FROM facturas WHERE idcliente=:c AND estado='No pagado'"), {"c": cid}).scalar():
            return
        if not c.execute(text("UPDATE usuarios SET estado='ACTIVO' WHERE id=:c AND estado='SUSPENDIDO'"), {"c": cid}).rowcount:
            return
    __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)
    try:
        from . import provision as _prov
        mk = _prov.seguro(_prov.estado_cliente, cid, False)
    except Exception:  # noqa: BLE001
        mk = ""
    crud.log(cid, operador_id, "Servicio Activado por pago BCP" + (f" | {mk}" if mk else " (pendiente de aplicar en el MikroTik)"))


def editar_item(iid: int, datos: dict, operador_id: int) -> dict:
    import json
    it = fila("SELECT * FROM iw_bcp_item WHERE id=:i", i=iid)
    if not it:
        raise ErrorBCP("Registro no encontrado")
    if it["estado"] == "exito":
        raise ErrorBCP("Este registro ya se pagó; no se puede editar.")
    try:
        pagado = datetime.strptime(datos["pagado"].strip()[:19], "%Y-%m-%d %H:%M:%S")
        monto = Decimal(str(datos["monto"]).replace(",", ".")).quantize(Decimal("0.01"))
        fac = int(re.sub(r"\D", "", str(datos["factura_id"])) or 0)
    except (ValueError, KeyError, ArithmeticError):
        raise ErrorBCP("Revisa la fecha (AAAA-MM-DD HH:MM:SS), el monto y el Nº de factura.")
    if monto <= 0 or not fac:
        raise ErrorBCP("Monto y factura deben ser válidos.")
    orig = it["original"] or json.dumps({k: str(it[k]) for k in ("codigo_cliente", "factura_id", "pagado", "operacion", "monto", "origen")})
    _guardar_item(iid, codigo_cliente=re.sub(r"\s", "", datos.get("codigo_cliente") or "")[:20], factura_id=fac, pagado=pagado,
                  operacion=(datos.get("operacion") or "").strip()[:20], monto=monto, origen=(datos.get("origen") or "")[:40],
                  estado="pendiente", detalle="Editado: pendiente de envío", editado=1, original=orig, operador=operador_id)
    _estado_lotes([int(it["lote_id"])])
    return item_dict(iid)


def item_dict(iid: int) -> dict:
    x = fila("SELECT * FROM iw_bcp_item WHERE id=:i", i=iid)
    return _fmt(x)


def _fmt(x: dict) -> dict:
    return {"id": x["id"], "lote": x["lote_id"], "cliente": x["codigo_cliente"], "factura": x["factura_id"],
            "fecha": x["pagado"].strftime("%Y-%m-%d %H:%M:%S") if x["pagado"] else "", "operacion": x["operacion"],
            "monto": float(x["monto"]), "exceso": float(x.get("exceso") or 0), "origen": x["origen"] or "", "estado": x["estado"],
            "editado": int(x.get("editado") or 0), "mensaje": x["detalle"] or ("Pendiente de envío" if x["estado"] == "pendiente" else ""),
            "respuesta": x.get("respuesta") or "",
            "idcliente": int(valor("SELECT idcliente FROM facturas WHERE id=:i", i=int(x["factura_id"] or 0)) or 0)}


def items_de(lotes: list[int]) -> list[dict]:
    if not lotes:
        return []
    return [_fmt(x) for x in filas("SELECT * FROM iw_bcp_item WHERE lote_id IN (" + ",".join(str(int(x)) for x in lotes) + ") ORDER BY lote_id, fila")]


def resumen(items: list[dict]) -> dict:
    r = {"total": len(items), "exito": 0, "ya": 0, "error": 0, "pendiente": 0, "recibido": 0.0, "validado": 0.0,
         "enviado": 0.0, "exceso": 0.0, "faltante": 0.0}
    vistas = set()
    for x in items:
        r["recibido"] += x["monto"]
        e = x["estado"]
        if e == "exito":
            r["exito"] += 1
            r["enviado"] += x["monto"]
            r["exceso"] += x["exceso"]
        elif e == "ya_procesado":
            r["ya"] += 1
        elif e == "pendiente":
            r["pendiente"] += 1
        else:
            r["error"] += 1
        if e in ("exito", "ya_procesado") and x["factura"] not in vistas:
            vistas.add(x["factura"])
            f = fila("SELECT total FROM facturas WHERE id=:i", i=x["factura"])
            r["validado"] += float(f["total"]) if f else 0
        if e == "err_monto":
            f = fila("SELECT total FROM facturas WHERE id=:i", i=x["factura"])
            if f:
                r["faltante"] += max(0.0, float(f["total"]) - x["monto"])
    return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items()}


def operacion_libre(op: str, excluir_item: int = 0) -> str | None:
    """Para corregir una transacción duplicada: op + dígito al final (0, 1 … 9), el primero que no esté usado
    ni en los pagos BCP del sistema ni en otro registro de los lotes."""
    op = re.sub(r"\s", "", op or "")
    for d in "0123456789":
        cand = op + d
        if fila("SELECT id FROM operaciones WHERE transaccion=:t AND forma_pago LIKE 'BCP%' LIMIT 1", t=cand):
            continue
        if fila("SELECT id FROM iw_bcp_item WHERE operacion=:t AND id<>:i LIMIT 1", t=cand, i=excluir_item):
            continue
        return cand
    return None
