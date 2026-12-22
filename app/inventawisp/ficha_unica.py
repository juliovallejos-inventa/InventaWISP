"""Una sola ficha por DNI / RUC (Julio 22/12/2026).

«Eso no debería permitirse: si se suspende o se retira queda el historial, y si regresa se le debe tener su historial».
  - No se crea un cliente, ni se cambia su documento, si otra ficha ya lo tiene (activa, suspendida o retirada).
  - El cliente retirado que vuelve usa su misma ficha: se reabre y se le agrega el servicio nuevo.
  - Las ventas «Servicio adicional» y «Migración» trabajan sobre la ficha que ya existe.
Las fichas que ya estaban repetidas se pueden seguir editando mientras no se les cambie el documento."""
from sqlalchemy import text

from .db import fila, filas, valor


def limpio(doc) -> str:
    return "".join(ch for ch in str(doc or "").upper() if ch.isalnum())


def es_doc(doc) -> bool:
    """Un documento de verdad: 8 caracteres o más, con números y que no sea un relleno (00000000)."""
    d = limpio(doc)
    return len(d) >= 8 and any(ch.isdigit() for ch in d) and len(set(d)) > 1


def fichas(doc, salvo: int = 0) -> list[dict]:
    """Fichas con ese documento: primero la activa, luego la suspendida, luego la retirada; la más nueva antes."""
    if not es_doc(doc):
        return []
    return [dict(x) for x in filas(
        "SELECT id, nombre, estado, cedula FROM usuarios WHERE UPPER(REPLACE(REPLACE(REPLACE(cedula,' ',''),'-',''),'.',''))=:d AND id<>:s "
        "ORDER BY FIELD(estado,'RETIRADO'), FIELD(estado,'SUSPENDIDO'), id DESC", d=limpio(doc), s=int(salvo or 0))]


def principal(doc, salvo: int = 0) -> dict | None:
    f = fichas(doc, salvo)
    return f[0] if f else None


def vigente(doc) -> dict | None:
    """La ficha de quien YA ES cliente (activo o suspendido); None si no tiene o si está retirado."""
    f = principal(doc)
    return f if f and f["estado"] != "RETIRADO" else None


def verificar(doc, cid: int = 0) -> None:
    """Lanza ValueError si el documento ya lo tiene otra ficha. Al editar, no estorba si el documento no cambia."""
    if cid and limpio(valor("SELECT cedula FROM usuarios WHERE id=:i", i=int(cid))) == limpio(doc):
        return
    f = principal(doc, cid)
    if f:
        como = {"RETIRADO": "está retirado: abre esa ficha y agrégale el servicio; al guardarlo se reabre con su historial",
                "SUSPENDIDO": "está suspendido: usa esa ficha y agrégale el servicio"}.get(f["estado"], "está activo: usa esa ficha y agrégale el servicio")
        raise ValueError(f"El documento {str(doc).strip()} ya está registrado en la ficha Nº {int(f['id'])} ({f['nombre']}), que {como}")


def deuda(cid: int) -> dict:
    x = fila("SELECT COUNT(*) n, COALESCE(SUM(total),0) t FROM facturas WHERE idcliente=:c AND estado='No pagado'", c=int(cid)) or {}
    return {"n": int(x.get("n") or 0), "total": float(x.get("t") or 0)}


def reabrir(c, cid: int, inst: dict | None = None) -> bool:
    """El cliente retirado vuelve: su ficha pasa a ACTIVO (dentro de la transacción `c`) y conserva facturas, pagos e historial.
    Con el pre registro de la venta se actualizan sus datos de contacto, su zona y su vendedor."""
    if not c.execute(text("UPDATE usuarios SET estado='ACTIVO' WHERE id=:i AND estado='RETIRADO'"), {"i": int(cid)}).rowcount:
        return False
    c.execute(text("UPDATE tblavisouser SET fecha_retirado='0000-00-00' WHERE cliente=:i"), {"i": int(cid)})
    if inst:
        for col, k in (("direccion_principal", "direccion"), ("movil", "movil"), ("telefono", "telefono"), ("correo", "email"), ("Vendedor", "Vendedor")):
            if str(inst.get(k) or "").strip():
                c.execute(text(f"UPDATE usuarios SET `{col}`=:v WHERE id=:i"), {"v": str(inst[k]).strip(), "i": int(cid)})
        if int(inst.get("zona") or 0):
            c.execute(text("UPDATE tblavisouser SET zona=:z WHERE cliente=:i"), {"z": int(inst["zona"]), "i": int(cid)})
    return True


def usuario_libre(doc, cid: int = 0, desde: int = 1) -> str:
    """Usuario PPPoE que no usa ningún servicio: DNI@ftth y, si ya está tomado, DNI-2@ftth, DNI-3@ftth…"""
    base = limpio(doc) or str(int(cid))
    usados = {str(x["pppuser"] or "").strip().lower() for x in filas("SELECT pppuser FROM tblservicios WHERE pppuser LIKE :p", p=base + "%")}
    for n in range(desde, 200):
        u = f"{base}{'' if n == 1 else f'-{n}'}@ftth"
        if u.lower() not in usados:
            return u
    return f"{base}@ftth"
