"""Módulo Carros (control vehicular) nativo de InventaWISP: tablas iw_car_* y migración desde el sistema PHP anterior.

Archivos (fotos, PDF de SOAT/revisión, licencias, comprobantes) en /archivos/carros/<carpeta>/<archivo>.
"""
import os
import shutil
import sqlite3

from sqlalchemy import text

from .db import engine, valor

ARCHIVOS = "/archivos/carros"
ESTADOS_VEHICULO = ["Activo", "Inactivo", "En taller", "En mantenimiento", "Dado de baja"]
TIPOS_VEHICULO = ["Auto", "Camioneta pick up", "Pick up", "Minivan", "Multiproposito", "Damas", "M1", "Particular", "Moto", "Camión", "Otro"]
TIPOS_MANT = ["Cambio de aceite", "Frenos", "Llantas", "Batería", "Afinamiento", "Suspensión", "Eléctrico", "Revisión general", "Otro"]

_SQL = [
    """CREATE TABLE IF NOT EXISTS iw_car_choferes (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(150) NOT NULL, dni VARCHAR(20) NULL,
       licencia VARCHAR(40) NOT NULL DEFAULT '', clase VARCHAR(20) NOT NULL DEFAULT '', licencia_archivo VARCHAR(255) NOT NULL DEFAULT '',
       licencia_emision DATE NULL, licencia_vence DATE NULL, licencia_notas TEXT, estado VARCHAR(12) NOT NULL DEFAULT 'Activo',
       creado DATETIME DEFAULT CURRENT_TIMESTAMP, actualizado DATETIME NULL, UNIQUE KEY u_nombre (nombre), UNIQUE KEY u_dni (dni))""",
    """CREATE TABLE IF NOT EXISTS iw_car_vehiculos (id INT AUTO_INCREMENT PRIMARY KEY, placa VARCHAR(12) NOT NULL, marca VARCHAR(60) NOT NULL,
       modelo VARCHAR(60) NOT NULL, anio INT NULL, color VARCHAR(30) NOT NULL DEFAULT '', serie VARCHAR(60) NOT NULL DEFAULT '',
       tipo VARCHAR(40) NOT NULL DEFAULT '', propiedad VARCHAR(10) NOT NULL DEFAULT 'Propio', estado VARCHAR(20) NOT NULL DEFAULT 'Activo',
       observaciones TEXT, foto VARCHAR(255) NOT NULL DEFAULT '', chofer_id INT NULL, registrado DATE NULL, creado_por INT NOT NULL DEFAULT 0,
       creado DATETIME DEFAULT CURRENT_TIMESTAMP, actualizado DATETIME NULL, UNIQUE KEY u_placa (placa))""",
    """CREATE TABLE IF NOT EXISTS iw_car_estados (id INT AUTO_INCREMENT PRIMARY KEY, vehiculo_id INT NOT NULL, antes VARCHAR(20) NULL,
       despues VARCHAR(20) NOT NULL, motivo VARCHAR(255) NOT NULL DEFAULT '', observaciones TEXT, operador INT NOT NULL DEFAULT 0,
       creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY v (vehiculo_id))""",
    """CREATE TABLE IF NOT EXISTS iw_car_categorias (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(80) NOT NULL, estado VARCHAR(10) NOT NULL DEFAULT 'Activo',
       creado DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY u (nombre))""",
    """CREATE TABLE IF NOT EXISTS iw_car_medios (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(60) NOT NULL, estado VARCHAR(10) NOT NULL DEFAULT 'Activo',
       creado DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY u (nombre))""",
    """CREATE TABLE IF NOT EXISTS iw_car_gastos (id INT AUTO_INCREMENT PRIMARY KEY, vehiculo_id INT NULL, fecha DATE NOT NULL, categoria_id INT NOT NULL,
       monto DECIMAL(12,2) NOT NULL, descripcion VARCHAR(255) NOT NULL, medio VARCHAR(60) NOT NULL DEFAULT '', comprobante VARCHAR(60) NOT NULL DEFAULT '',
       archivo VARCHAR(255) NOT NULL DEFAULT '', observaciones TEXT, estado VARCHAR(10) NOT NULL DEFAULT 'Activo', motivo_anulado VARCHAR(255) NULL,
       anulado_por INT NULL, anulado DATETIME NULL, origen_tipo VARCHAR(20) NULL, origen_id INT NULL, creado_por INT NOT NULL DEFAULT 0,
       creado DATETIME DEFAULT CURRENT_TIMESTAMP, actualizado DATETIME NULL, KEY v (vehiculo_id), KEY f (fecha))""",
    """CREATE TABLE IF NOT EXISTS iw_car_ingresos (id INT AUTO_INCREMENT PRIMARY KEY, fecha DATE NOT NULL, monto DECIMAL(12,2) NOT NULL,
       concepto VARCHAR(255) NOT NULL, medio VARCHAR(60) NOT NULL DEFAULT '', operacion VARCHAR(60) NOT NULL DEFAULT '', observacion TEXT,
       estado VARCHAR(10) NOT NULL DEFAULT 'Activo', motivo_anulado VARCHAR(255) NULL, anulado_por INT NULL, anulado DATETIME NULL,
       creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, actualizado DATETIME NULL, KEY f (fecha))""",
    """CREATE TABLE IF NOT EXISTS iw_car_documentos (id INT AUTO_INCREMENT PRIMARY KEY, vehiculo_id INT NOT NULL, tipo VARCHAR(10) NOT NULL,
       proveedor VARCHAR(100) NOT NULL, numero VARCHAR(60) NOT NULL DEFAULT '', inicio DATE NOT NULL, vence DATE NOT NULL, resultado VARCHAR(40) NOT NULL DEFAULT '',
       monto DECIMAL(12,2) NOT NULL DEFAULT 0, notas TEXT, archivo VARCHAR(255) NOT NULL DEFAULT '', gasto_id INT NULL, creado_por INT NOT NULL DEFAULT 0,
       creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY v (vehiculo_id))""",
    """CREATE TABLE IF NOT EXISTS iw_car_mantenimientos (id INT AUTO_INCREMENT PRIMARY KEY, vehiculo_id INT NOT NULL, tipo VARCHAR(40) NOT NULL,
       titulo VARCHAR(150) NOT NULL, realizado DATE NULL, kilometraje INT NULL, taller VARCHAR(100) NOT NULL DEFAULT '', descripcion TEXT,
       inicio DATE NOT NULL, estimado DATE NOT NULL, estado VARCHAR(12) NOT NULL DEFAULT 'Pendiente', completado DATETIME NULL,
       eliminado DATETIME NULL, motivo_eliminado VARCHAR(255) NULL, eliminado_por INT NULL, creado_por INT NOT NULL DEFAULT 0, actualizado_por INT NULL,
       creado DATETIME DEFAULT CURRENT_TIMESTAMP, actualizado DATETIME NULL, KEY v (vehiculo_id))""",
]
_LISTO = False


def tablas():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        for s in _SQL:
            c.execute(text(s))
        if not c.execute(text("SELECT COUNT(*) FROM iw_car_categorias")).scalar():
            for n in ("Combustible", "Mantenimiento", "Reparación", "Repuestos", "Llantas", "Lavado", "Peaje", "Estacionamiento", "SOAT",
                      "Revisión técnica", "Seguro", "Otros"):
                c.execute(text("INSERT IGNORE INTO iw_car_categorias (nombre) VALUES (:n)"), {"n": n})
        if not c.execute(text("SELECT COUNT(*) FROM iw_car_medios")).scalar():
            for n in ("Efectivo", "Yape", "Plin", "Transferencia", "Depósito", "Tarjeta", "Otro"):
                c.execute(text("INSERT IGNORE INTO iw_car_medios (nombre) VALUES (:n)"), {"n": n})
    from . import crm
    crm.tablas()  # los choferes y sus licencias están en ERP › Personal
    _LISTO = True


def ajuste(clave: str, defecto: str = "") -> str:
    return valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c="carros_" + clave) or defecto


def guardar_ajuste(clave: str, v: str):
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES (:c, :v)"), {"c": "carros_" + clave, "v": v})


# ---------------------------------------------------------------- migración desde el sistema PHP (SQLite + storage/uploads)
def migrar(sqlite_path: str, uploads_dir: str, usuarios: dict[int, int]) -> dict:
    """Copia todo desde la base SQLite del sistema anterior. `usuarios` = {id usuario carros: id operador Inventa ISP}.
    Conserva los mismos id. Solo corre sobre tablas vacías (no duplica)."""
    tablas()
    if valor("SELECT COUNT(*) FROM iw_car_vehiculos"):
        raise RuntimeError("El módulo ya tiene vehículos: la migración solo se hace una vez")
    s = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    s.row_factory = sqlite3.Row
    u = lambda i: usuarios.get(int(i or 0), 1)  # noqa: E731
    f = lambda p: (p or "").replace("storage/uploads/", "", 1)  # noqa: E731
    d = lambda v: (v or None) if v and str(v)[:4] != "0000" else None  # noqa: E731
    n = {}
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_car_categorias")); c.execute(text("DELETE FROM iw_car_medios"))
        for r in s.execute("SELECT * FROM categories"):
            c.execute(text("INSERT INTO iw_car_categorias (id, nombre, estado, creado) VALUES (:i, :n, :e, :c)"),
                      {"i": r["id"], "n": r["name"], "e": r["status"], "c": r["created_at"]})
        for r in s.execute("SELECT * FROM payment_methods"):
            c.execute(text("INSERT INTO iw_car_medios (id, nombre, estado, creado) VALUES (:i, :n, :e, :c)"),
                      {"i": r["id"], "n": r["name"], "e": r["status"], "c": r["created_at"]})
        for r in s.execute("SELECT * FROM drivers"):
            c.execute(text("INSERT INTO iw_car_choferes (id, nombre, dni, licencia, clase, licencia_archivo, licencia_emision, licencia_vence, licencia_notas, "
                           "estado, creado, actualizado) VALUES (:i, :n, :dni, :l, :cl, :a, :em, :ve, :no, :e, :c, :up)"),
                      {"i": r["id"], "n": r["full_name"], "dni": r["dni"] or None, "l": r["license_number"] or "", "cl": r["license_class"] or "",
                       "a": f(r["license_file"]), "em": d(r["license_issue_date"]), "ve": d(r["license_expiry_date"]), "no": r["license_notes"],
                       "e": r["status"], "c": r["created_at"], "up": r["updated_at"]})
        for r in s.execute("SELECT * FROM vehicles"):
            c.execute(text("INSERT INTO iw_car_vehiculos (id, placa, marca, modelo, anio, color, serie, tipo, propiedad, estado, observaciones, foto, chofer_id, "
                           "registrado, creado_por, creado, actualizado) VALUES (:i, :p, :ma, :mo, :a, :co, :se, :t, :pr, :e, :ob, :fo, :ch, :re, :cp, :c, :up)"),
                      {"i": r["id"], "p": r["plate"], "ma": r["brand"], "mo": r["model"], "a": r["year"], "co": r["color"] or "", "se": r["serial_number"] or "",
                       "t": r["vehicle_type"] or "", "pr": r["ownership_type"] or "Propio", "e": r["status"], "ob": r["observations"], "fo": f(r["photo"]),
                       "ch": r["driver_id"], "re": d(r["registered_date"]), "cp": u(r["created_by"]), "c": r["created_at"], "up": r["updated_at"]})
        for r in s.execute("SELECT * FROM vehicle_status_history"):
            c.execute(text("INSERT INTO iw_car_estados (id, vehiculo_id, antes, despues, motivo, observaciones, operador, creado) "
                           "VALUES (:i, :v, :a, :d, :m, :o, :op, :c)"),
                      {"i": r["id"], "v": r["vehicle_id"], "a": r["old_status"], "d": r["new_status"], "m": r["reason"] or "", "o": r["observations"],
                       "op": u(r["user_id"]), "c": r["created_at"]})
        for r in s.execute("SELECT * FROM expenses"):
            c.execute(text("INSERT INTO iw_car_gastos (id, vehiculo_id, fecha, categoria_id, monto, descripcion, medio, comprobante, archivo, observaciones, estado, "
                           "motivo_anulado, anulado_por, anulado, origen_tipo, origen_id, creado_por, creado, actualizado) VALUES (:i, :v, :f, :ca, :m, :de, :me, "
                           ":co, :ar, :ob, :e, :mo, :ap, :an, :ot, :oi, :cp, :c, :up)"),
                      {"i": r["id"], "v": r["vehicle_id"], "f": r["date"], "ca": r["category_id"], "m": r["amount"], "de": r["description"],
                       "me": r["payment_method"] or "", "co": r["receipt_number"] or "", "ar": f(r["file_path"]), "ob": r["observations"],
                       "e": "Anulado" if r["status"] != "Activo" else "Activo", "mo": r["void_reason"], "ap": u(r["voided_by"]) if r["voided_by"] else None,
                       "an": r["voided_at"], "ot": r["source_type"], "oi": r["source_id"], "cp": u(r["created_by"]), "c": r["created_at"], "up": r["updated_at"]})
        for r in s.execute("SELECT * FROM income"):
            c.execute(text("INSERT INTO iw_car_ingresos (id, fecha, monto, concepto, medio, operacion, observacion, estado, motivo_anulado, anulado_por, anulado, "
                           "creado_por, creado, actualizado) VALUES (:i, :f, :m, :co, :me, :op, :ob, :e, :mo, :ap, :an, :cp, :c, :up)"),
                      {"i": r["id"], "f": r["date"], "m": r["amount"], "co": r["concept"], "me": r["method"] or "", "op": r["operation_number"] or "",
                       "ob": r["observation"], "e": "Anulado" if r["status"] != "Activo" else "Activo", "mo": r["void_reason"],
                       "ap": u(r["voided_by"]) if r["voided_by"] else None, "an": r["voided_at"], "cp": u(r["created_by"]), "c": r["created_at"], "up": r["updated_at"]})
        for r in s.execute("SELECT * FROM documents"):
            c.execute(text("INSERT INTO iw_car_documentos (id, vehiculo_id, tipo, proveedor, numero, inicio, vence, resultado, monto, notas, archivo, gasto_id, "
                           "creado_por, creado) VALUES (:i, :v, :t, :p, :n, :in, :ve, :r, :m, :no, :a, :g, :cp, :c)"),
                      {"i": r["id"], "v": r["vehicle_id"], "t": r["type"], "p": r["provider"], "n": r["document_number"] or "", "in": r["start_date"],
                       "ve": r["expiry_date"], "r": r["result"] or "", "m": r["amount"] or 0, "no": r["notes"], "a": f(r["file_path"]), "g": r["expense_id"],
                       "cp": u(r["created_by"]), "c": r["created_at"]})
        for r in s.execute("SELECT * FROM vehicle_maintenance"):
            c.execute(text("INSERT INTO iw_car_mantenimientos (id, vehiculo_id, tipo, titulo, realizado, kilometraje, taller, descripcion, inicio, estimado, estado, "
                           "completado, eliminado, motivo_eliminado, eliminado_por, creado_por, actualizado_por, creado, actualizado) VALUES (:i, :v, :t, :ti, :re, "
                           ":km, :ta, :de, :in, :es, :e, :co, :el, :me, :ep, :cp, :ap, :c, :up)"),
                      {"i": r["id"], "v": r["vehicle_id"], "t": r["maintenance_type"], "ti": r["title"], "re": d(r["performed_date"]), "km": r["mileage"],
                       "ta": r["workshop"] or "", "de": r["description"], "in": r["start_date"], "es": r["estimated_date"], "e": r["status"], "co": r["completed_at"],
                       "el": r["deleted_at"], "me": r["delete_reason"], "ep": u(r["deleted_by"]) if r["deleted_by"] else None, "cp": u(r["created_by"]),
                       "ap": u(r["updated_by"]) if r["updated_by"] else None, "c": r["created_at"], "up": r["updated_at"]})
    for k, v in (("expiry_warning_days", "aviso_dias"), ("allow_general_expense", "gasto_general")):
        x = s.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone()
        if x:
            guardar_ajuste(v, str(x[0]))
    for t in ("iw_car_vehiculos", "iw_car_choferes", "iw_car_gastos", "iw_car_ingresos", "iw_car_documentos", "iw_car_mantenimientos", "iw_car_estados"):
        n[t] = valor(f"SELECT COUNT(*) FROM {t}")
    # archivos
    copiados = 0
    if os.path.isdir(uploads_dir):
        for raiz, _, archivos in os.walk(uploads_dir):
            for a in archivos:
                if a.startswith(".") or a.endswith((".php", ".htaccess")):
                    continue
                src = os.path.join(raiz, a)
                dst = os.path.join(ARCHIVOS, os.path.relpath(src, uploads_dir))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                copiados += 1
    n["archivos"] = copiados
    return n
