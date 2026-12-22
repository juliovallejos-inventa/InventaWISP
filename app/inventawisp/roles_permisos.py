"""Roles de permisos (Julio 21/12/2026): Ajustes › Gestión personal tiene dos pestañas.

- «Operadores»: la lista general; en cada operador se elige su rol de permisos (o «Personalizado»).
- «Roles y permisos»: se crean los roles y se editan sus permisos. Al guardar un rol, sus permisos se copian a todos
  los operadores que lo tienen asignado, así se cambia en un solo lugar.
Un operador con rol tiene exactamente los permisos del rol (en su ficha se ven, pero se editan en el rol).
"""
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud, permisos
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/ajustes/operadores/roles"
PESTANAS = [("operadores", "/ajustes/operadores", "Operadores"), ("roles", BASE, "Roles y permisos")]


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_roles_permisos (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(80) NOT NULL, "
                       "descripcion VARCHAR(250) NOT NULL DEFAULT '', acceso MEDIUMTEXT, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "actualizado DATETIME NULL, UNIQUE KEY (nombre)) DEFAULT CHARSET=utf8mb4"))
        # perfil: tipo ERP al que corresponde el rol; un usuario nuevo de ese tipo nace con los permisos del rol
        c.execute(text("ALTER TABLE iw_roles_permisos ADD COLUMN IF NOT EXISTS perfil VARCHAR(30) NOT NULL DEFAULT ''"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_operador_rol (login_id INT PRIMARY KEY, rol_id INT NOT NULL, KEY (rol_id))"))


def roles() -> list:
    tablas()
    return [dict(x) for x in filas("SELECT id, nombre FROM iw_roles_permisos ORDER BY nombre")]


def de_operador(oid: int) -> int:
    tablas()
    return int(valor("SELECT rol_id FROM iw_operador_rol WHERE login_id=:i", i=int(oid or 0)) or 0)


def acceso_de(rid: int) -> str:
    return valor("SELECT acceso FROM iw_roles_permisos WHERE id=:i", i=int(rid)) or ""


def acceso_de_perfil(perfil: str) -> str:
    """Permisos del rol que corresponde a un tipo ERP (vacío si no hay)."""
    tablas()
    return (valor("SELECT acceso FROM iw_roles_permisos WHERE perfil=:p ORDER BY id LIMIT 1", p=perfil) or "") if perfil else ""


def campos_de(rid: int) -> list:
    """Nombres de los interruptores (p:…) que el rol tiene encendidos, para cargarlos en la ficha del operador."""
    return [i["campo"] for s in permisos.vista(acceso_de(rid)) for c in s["columnas"] for i in c["permisos"] if i["on"]]


def asignar(oid: int, rid: int) -> None:
    tablas()
    with engine.begin() as c:
        if rid:
            c.execute(text("REPLACE INTO iw_operador_rol (login_id, rol_id) VALUES (:o, :r)"), {"o": int(oid), "r": int(rid)})
        else:
            c.execute(text("DELETE FROM iw_operador_rol WHERE login_id=:o"), {"o": int(oid)})


def _activos(acceso_php: str) -> frozenset:
    return frozenset(i["campo"] for s in permisos.vista(acceso_php or "") for c in s["columnas"] for i in c["permisos"] if i["on"])


def revisar(oid: int, enlazar: bool = False) -> None:
    """Tras cambiarle permisos a un operador desde otra pantalla (Personal, Organización): si ya no coinciden con su rol,
    queda «Personalizado». enlazar: si no tiene rol y sus permisos son idénticos a los de uno, se le pone ese."""
    tablas()
    suyos, rid = _activos(valor("SELECT acceso FROM login WHERE id=:i", i=int(oid)) or ""), de_operador(oid)
    if rid and _activos(acceso_de(rid)) != suyos:
        asignar(oid, 0)
        rid = 0
    if not rid and enlazar and suyos and int(oid) != 1:
        for x in roles():
            if _activos(acceso_de(x["id"])) == suyos:
                asignar(oid, x["id"])
                break


def _aplicar(rid: int) -> int:
    """Copia los permisos del rol a sus operadores (conserva llaves que no están en el árbol)."""
    from . import acceso
    ac = acceso_de(rid)
    form = {i["campo"]: "1" for s in permisos.vista(ac) for c in s["columnas"] for i in c["permisos"] if i["on"]}
    ops = [int(x["login_id"]) for x in filas("SELECT login_id FROM iw_operador_rol WHERE rol_id=:r", r=int(rid))]
    with engine.begin() as c:
        for o in ops:
            if o == 1:
                continue
            actual = valor("SELECT acceso FROM login WHERE id=:i", i=o) or ""
            c.execute(text("UPDATE login SET acceso=:a WHERE id=:i"), {"a": permisos.guardar(actual, form), "i": o})
    for o in ops:
        acceso.olvidar(o)
    return len(ops)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    q = (sep + "ok=" + quote(ok)) if ok else ((sep + "error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


@r.get(BASE)
def lista(request: Request):
    tablas()
    xs = [dict(x) for x in filas(
        "SELECT r.id, r.nombre, r.descripcion, r.acceso, COUNT(o.login_id) n, GROUP_CONCAT(l.nombre ORDER BY l.nombre SEPARATOR ', ') ops "
        "FROM iw_roles_permisos r LEFT JOIN iw_operador_rol o ON o.rol_id=r.id LEFT JOIN login l ON l.id=o.login_id GROUP BY r.id ORDER BY r.nombre")]
    for x in xs:
        v = permisos.vista(x.pop("acceso") or "")
        x["activos"] = sum(s["activos"] for s in v)
        x["total"] = sum(s["total"] for s in v)
    return _pagina(request, "roles_permisos.html", titulo="Gestión personal", pestanas=PESTANAS, pestana="roles", roles=xs)


@r.get(BASE + "/nuevo")
@r.get(BASE + "/{rid:int}")
def ficha(request: Request, rid: int = 0, copiar: int = 0, de_rol: int = 0):
    tablas()
    x = dict(fila("SELECT * FROM iw_roles_permisos WHERE id=:i", i=rid) or {}) if rid else {}
    if rid and not x:
        return _ir(BASE, error="Rol no encontrado")
    ac = x.get("acceso") or ""
    base = ""
    if not rid and de_rol:  # copia de otro rol
        o = fila("SELECT nombre, descripcion, acceso FROM iw_roles_permisos WHERE id=:i", i=de_rol)
        if o:
            ac, base = o["acceso"] or "", o["nombre"]
            x = {"nombre": f"{o['nombre'][:70]} (copia)", "descripcion": o["descripcion"]}
    elif not rid and copiar:  # nuevo rol a partir de los permisos de un operador
        ac = valor("SELECT acceso FROM login WHERE id=:i", i=copiar) or ""
        base = valor("SELECT nombre FROM login WHERE id=:i", i=copiar) or ""
    ops = [dict(o) for o in filas("SELECT l.id, l.nombre, l.username FROM iw_operador_rol o JOIN login l ON l.id=o.login_id "
                                  "WHERE o.rol_id=:r ORDER BY l.nombre", r=rid)] if rid else []
    operadores = [dict(o) for o in filas("SELECT id, nombre FROM login WHERE estado=1 AND id<>1 ORDER BY nombre")]
    return _pagina(request, "rol_permisos.html", titulo=("Rol: " + x["nombre"]) if rid else "Nuevo rol", pestanas=PESTANAS, pestana="roles",
                   rol=x, ops=ops, operadores=operadores, base=base, todos_roles=roles(), de_rol=de_rol, copiar=copiar, permisos=permisos.vista(ac), erp={"solo_erp": 0})


@r.post(BASE + "/nuevo")
@r.post(BASE + "/{rid:int}")
async def guardar(request: Request, rid: int = 0):
    tablas()
    form = await request.form()
    nombre = (form.get("nombre") or "").strip()[:80]
    if not nombre:
        return _ir(f"{BASE}/{rid or 'nuevo'}", error="El nombre del rol es obligatorio")
    if valor("SELECT COUNT(*) FROM iw_roles_permisos WHERE nombre=:n AND id<>:i", n=nombre, i=rid):
        return _ir(f"{BASE}/{rid or 'nuevo'}", error="Ya existe un rol con ese nombre")
    actual = acceso_de(rid) if rid else ""
    datos = {"n": nombre, "d": (form.get("descripcion") or "").strip()[:250], "a": permisos.guardar(actual, form)}
    with engine.begin() as c:
        if rid:
            c.execute(text("UPDATE iw_roles_permisos SET nombre=:n, descripcion=:d, acceso=:a, actualizado=NOW() WHERE id=:i"), {**datos, "i": rid})
        else:
            rid = c.execute(text("INSERT INTO iw_roles_permisos (nombre, descripcion, acceso) VALUES (:n, :d, :a)"), datos).lastrowid
    for o in form.getlist("asignar"):
        if o and int(o) != 1:
            asignar(int(o), rid)
    n = _aplicar(rid)
    crud.log(0, int(request.state.op["id"]), f"Rol de permisos «{nombre}» guardado; aplicado a {n} operador(es)")
    return _ir(f"{BASE}/{rid}", ok=f"Rol guardado. Sus permisos se aplicaron a {n} operador(es)")


@r.post(BASE + "/{rid:int}/quitar/{oid:int}")
def quitar(request: Request, rid: int, oid: int):
    """El operador deja el rol y queda «Personalizado» con los mismos permisos que tenía."""
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_operador_rol WHERE login_id=:o AND rol_id=:r"), {"o": oid, "r": rid})
    crud.log(0, int(request.state.op["id"]), f"Operador {oid} sale del rol de permisos {rid} (queda personalizado)")
    return _ir(f"{BASE}/{rid}", ok="El operador quedó con permisos personalizados (conserva los que tenía)")


@r.post(BASE + "/{rid:int}/eliminar")
def eliminar(request: Request, rid: int):
    n = int(valor("SELECT COUNT(*) FROM iw_operador_rol WHERE rol_id=:r", r=rid) or 0)
    if n:
        return _ir(f"{BASE}/{rid}", error=f"El rol tiene {n} operador(es). Quítalos o cámbialos de rol antes de eliminarlo")
    nombre = valor("SELECT nombre FROM iw_roles_permisos WHERE id=:i", i=rid) or ""
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_roles_permisos WHERE id=:i"), {"i": rid})
    crud.log(0, int(request.state.op["id"]), f"Rol de permisos «{nombre}» eliminado")
    return _ir(BASE, ok="Rol eliminado")
