"""Inicio de sesión de operadores.

Los operadores son los de la tabla `login` de MikroWISP (clave en MD5). La primera vez
que un operador entra, su clave se guarda con bcrypt en `iw_operador_clave`; desde ahí
se usa solo esa, y cambiarla en InventaWISP no afecta a MikroWISP.
"""
import hashlib
import hmac
import os

import bcrypt
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .db import engine, fila
from sqlalchemy import text

_firmador = URLSafeTimedSerializer(os.environ.get("APP_SECRET", "dev-inseguro"), salt="sesion")
COOKIE = "iw_sesion"
DURACION = 12 * 3600


def preparar_tablas() -> None:
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_operador_clave ("
            " login_id INT PRIMARY KEY,"
            " hash VARCHAR(100) NOT NULL,"
            " actualizado TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        ))
        # Índices de rendimiento (no cambian datos; MikroWISP no los tiene)
        for sql in ("CREATE INDEX IF NOT EXISTS iw_pppuser ON tblservicios (pppuser)",
                    "CREATE INDEX IF NOT EXISTS iw_radacct_user ON radacct (username)",
                    "CREATE INDEX IF NOT EXISTS iw_fe_idfactura ON factura_electronica_peru (idfactura)"):
            try:
                c.execute(text(sql))
            except Exception:  # noqa: BLE001
                pass


def autenticar(usuario: str, clave: str) -> dict | None:
    op = fila(
        "SELECT id, username, nombre, privilege, password FROM login "
        "WHERE username = :u AND estado = 1",
        u=usuario.strip(),
    )
    if not op:
        return None
    propio = fila("SELECT hash FROM iw_operador_clave WHERE login_id = :i", i=op["id"])
    if propio:
        ok = bcrypt.checkpw(clave.encode(), propio["hash"].encode())
    else:
        md5 = hashlib.md5(clave.encode()).hexdigest()
        ok = hmac.compare_digest(md5, (op["password"] or "").lower())
        if ok:
            h = bcrypt.hashpw(clave.encode(), bcrypt.gensalt()).decode()
            with engine.begin() as c:
                c.execute(text("INSERT INTO iw_operador_clave (login_id, hash) VALUES (:i, :h)"),
                          {"i": op["id"], "h": h})
    if not ok:
        return None
    return {"id": op["id"], "usuario": op["username"], "nombre": op["nombre"] or op["username"],
            "nivel": int(op["privilege"] or 0)}


def crear_cookie(op: dict) -> str:
    return _firmador.dumps(op)


def leer_cookie(valor: str | None) -> dict | None:
    if not valor:
        return None
    try:
        return _firmador.loads(valor, max_age=DURACION)
    except BadSignature:
        return None


# «Ver como»: mientras el administrador navega como otro usuario, los registros llevan «usuario-admin»
from contextvars import ContextVar  # noqa: E402

VIA_ADMIN: ContextVar[str] = ContextVar("via_admin", default="")


def marca(texto: str) -> str:
    """Antepone «[usuario-admin]» al texto de un registro si lo hizo el administrador viendo como ese usuario."""
    via = VIA_ADMIN.get()
    return f"[{via}] {texto}" if via and not (texto or "").startswith(f"[{via}]") else texto

