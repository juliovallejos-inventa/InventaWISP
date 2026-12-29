"""Utilidades para pantallas de lista + formulario (mismo patrón que MikroWISP: panel azul,
tabla con acciones Editar/Eliminar y botón Nuevo).

Un `Campo` describe un dato del formulario. Los de tipo "clave" nunca se muestran: si se
dejan vacíos se conserva el valor guardado.
"""
from dataclasses import dataclass, field

from sqlalchemy import text

from .db import engine


@dataclass
class Campo:
    nombre: str              # columna en la tabla
    etiqueta: str
    tipo: str = "texto"      # texto, numero, clave, select, area, check, fecha, fechahora (calendario + «Hoy»), color
    opciones: list = field(default_factory=list)   # [(valor, texto)] para select
    ayuda: str = ""
    requerido: bool = False
    placeholder: str = ""    # texto gris de ejemplo, como MikroWISP
    prefijo: str = ""        # caja a la izquierda (ej. "S/.")
    sufijo: str = ""         # caja a la derecha (ej. "%", "Kbps")
    nota: str = ""           # texto naranja bajo el campo (ej. "* Texto para facturación")
    tip: str = ""            # icono (?) con explicación al pasar el mouse
    remoto: str = ""         # select con buscador que trae las opciones del servidor mientras se escribe (URL que devuelve [{id, nombre}])


def valores_form(campos: list[Campo], form) -> dict:
    datos = {}
    for c in campos:
        if c.tipo == "archivo":
            continue
        if c.tipo in ("check", "switch"):
            datos[c.nombre] = "on" if form.get(c.nombre) else ""
            continue
        if c.tipo == "casillas":  # varias opciones marcadas → "1,4,7"
            validas = {str(o[0]) for o in c.opciones}
            datos[c.nombre] = ",".join(v for v in form.getlist(c.nombre) if str(v) in validas)
            continue
        v = (form.get(c.nombre) or "").strip()
        if c.tipo == "clave" and not v:
            continue  # se mantiene la clave guardada
        if c.tipo == "numero":
            v = v or "0"
        if c.tipo == "fechahora":  # el calendario del navegador manda 2026-12-29T08:00
            v = v.replace("T", " ")
        if c.requerido and not v:
            raise ValueError(f"Falta: {c.etiqueta}")
        datos[c.nombre] = v
    return datos


def guardar(tabla: str, pk: str, ident, datos: dict) -> int:
    if tabla == "usuarios" and "cedula" in datos:  # una sola ficha por DNI / RUC, venga de donde venga (Julio 22/12)
        from . import ficha_unica
        ficha_unica.verificar(datos["cedula"], int(ident or 0))
    with engine.begin() as c:
        if ident:
            sets = ", ".join(f"`{k}`=:{k}" for k in datos)
            if sets:
                c.execute(text(f"UPDATE `{tabla}` SET {sets} WHERE `{pk}`=:__id"), {**datos, "__id": ident})
            return int(ident)
        cols = ", ".join(f"`{k}`" for k in datos)
        vals = ", ".join(f":{k}" for k in datos)
        return c.execute(text(f"INSERT INTO `{tabla}` ({cols}) VALUES ({vals})"), datos).lastrowid


def eliminar(tabla: str, pk: str, ident) -> None:
    with engine.begin() as c:
        c.execute(text(f"DELETE FROM `{tabla}` WHERE `{pk}`=:i"), {"i": ident})


def ajustes_leer(claves: list[str]) -> dict:
    from .db import filas
    if not claves:
        return {}
    marcas = ", ".join(f":k{i}" for i in range(len(claves)))
    r = {x["setting"]: x["value"] for x in filas(
        f"SELECT setting, value FROM tblconfiguration WHERE setting IN ({marcas})",
        **{f"k{i}": k for i, k in enumerate(claves)})}
    return {k: r.get(k, "") for k in claves}


def ajustes_guardar(datos: dict) -> None:
    with engine.begin() as c:
        for k, v in datos.items():
            n = c.execute(text("UPDATE tblconfiguration SET value=:v WHERE setting=:k"), {"k": k, "v": v}).rowcount
            if not n:
                existe = c.execute(text("SELECT COUNT(*) FROM tblconfiguration WHERE setting=:k"), {"k": k}).scalar()
                if not existe:
                    c.execute(text("INSERT INTO tblconfiguration (setting, value) VALUES (:k, :v)"), {"k": k, "v": v})


_cols_cache: dict = {}


def completar(tabla: str, datos: dict) -> dict:
    """Agrega valores vacíos para las columnas NOT NULL sin valor por defecto (MikroWISP tiene
    muchas), así el INSERT funciona aunque el servidor use modo estricto."""
    if tabla not in _cols_cache:
        from .db import filas
        _cols_cache[tabla] = filas(
            "SELECT column_name c, data_type t FROM information_schema.columns WHERE table_schema=DATABASE() "
            "AND table_name=:t AND is_nullable='NO' AND column_default IS NULL AND extra=''", t=tabla)
    out = dict(datos)
    for x in _cols_cache[tabla]:
        if x["c"] not in out:
            t = x["t"]
            out[x["c"]] = 0 if t in ("int", "tinyint", "smallint", "bigint", "decimal", "float", "double") else (
                "0000-00-00" if t == "date" else ("0000-00-00 00:00:00" if t in ("datetime", "timestamp") else ""))
    return out


def log(idcliente: int, operador: int, texto: str, tipolog: int = 0) -> None:
    """Registro de actividad en logsistema, igual que MikroWISP (la columna es latin1: se cambian símbolos que no caben)."""
    from .seguridad import marca
    texto = marca(texto or "").translate({0x2192: "->", 0x2013: "-", 0x2014: "-", 0x2026: "...", 0x201c: '"', 0x201d: '"', 0x2018: "'", 0x2019: "'"})
    texto = texto.encode("latin-1", "replace").decode("latin-1")
    with engine.begin() as c:
        c.execute(text("INSERT INTO logsistema (log, operador, idcliente, tipolog, data_cambios) "
                       "VALUES (:l, :o, :c, :t, '')"), {"l": texto, "o": operador, "c": idcliente or 0, "t": tipolog})


def volver_ficha(request, defecto: str) -> str:
    """Si la acción se hizo desde la ficha de un cliente, vuelve a esa misma pestaña."""
    from urllib.parse import urlsplit
    u = urlsplit(request.headers.get("referer", ""))
    if u.path.startswith("/clientes/"):
        q = "&".join(x for x in u.query.split("&") if x and not x.startswith(("ok=", "error=")))
        return u.path + ("?" + q if q else "")
    return defecto


def volver_ref(request, defecto: str) -> str:
    """Vuelve a la página desde donde se hizo la acción (lista o ficha), sin los avisos ok/error anteriores."""
    from urllib.parse import urlsplit
    u = urlsplit(request.headers.get("referer", ""))
    if u.path and u.path.startswith("/") and not u.path.startswith("//"):
        q = "&".join(x for x in u.query.split("&") if x and not x.startswith(("ok=", "error=", "modal=")))
        return u.path + ("?" + q if q else "")
    return defecto
