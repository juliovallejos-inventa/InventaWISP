"""Almacén: qué series del almacén ya están instaladas en un cliente (Julio 23/12/2026).

Paul contó los equipos entre el 18 y el 23/12 y parte de ellos se instaló antes de aplicar el conteo. Aquí se cruza cada
serie con lo instalado (servicio del cliente, vínculo de la ONU, órdenes con cambio de equipo e InventaOLT) para que no
entre como disponible, no se entregue otra vez y, de ahora en adelante, salga sola del stock cuando el técnico la instala.

La misma ONU puede estar escrita con otro prefijo (XPON…, 5850…, solo el final): se comparan los últimos 8 caracteres.
"""
import logging
from datetime import datetime

from sqlalchemy import text

from .db import engine, filas, valor

log = logging.getLogger(__name__)
AUTO = "instalada"  # motivo de las salidas que hace el sistema al instalar


def clave(s) -> str:
    n = "".join(ch for ch in str(s or "").upper() if ch.isalnum())
    return n[-8:] if len(n) >= 8 else ""


def _hay(tabla: str) -> bool:
    return bool(valor("SHOW TABLES LIKE :t", t=tabla))


def en_uso(con_olt: bool = False) -> tuple[dict[str, dict], str]:
    """{clave: {serie, cliente_id, nombre, estado, desde, en_linea}} de todo lo instalado, y el error de InventaOLT si no respondió."""
    res: dict[str, dict] = {}
    for x in filas("SELECT s.onu_sn, s.instalado, u.id, u.nombre, u.estado FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente "
                   "WHERE COALESCE(s.onu_sn,'')<>'' ORDER BY u.estado='ACTIVO'"):
        k = clave(x["onu_sn"])
        if k:
            res[k] = {"serie": x["onu_sn"], "cliente_id": int(x["id"]), "nombre": x["nombre"] or "", "estado": x["estado"] or "",
                      "desde": None, "en_linea": False}
    fechas = []
    if _hay("iw_onu_vinculo"):
        fechas += filas("SELECT sn, idcliente c, creado f FROM iw_onu_vinculo")
    if _hay("iw_erp_ordenes"):
        fechas += filas("SELECT onu_nueva sn, cliente_id c, reemplazado f FROM iw_erp_ordenes WHERE onu_nueva<>'' AND reemplazado IS NOT NULL")
    for x in fechas:
        d = res.get(clave(x["sn"]))
        if d and d["cliente_id"] == int(x["c"] or 0) and x["f"] and (not d["desde"] or x["f"] > d["desde"]):
            d["desde"] = x["f"]
    if not con_olt:
        return res, ""
    try:
        from . import olt
        for o in olt.datos()["onus"]:
            k, linea = clave(o.get("sn")), o.get("grupo") == "online"
            if k in res:
                res[k]["en_linea"] = res[k]["en_linea"] or linea
            elif k and linea:  # conectada en la OLT aunque ningún servicio la tenga anotada
                cid = int(o.get("idcliente") or 0)
                u = filas("SELECT nombre, estado FROM usuarios WHERE id=:i", i=cid) if cid else []
                res[k] = {"serie": o.get("sn"), "cliente_id": cid, "nombre": u[0]["nombre"] if u else str(o.get("nombre") or "Sin cliente vinculado"),
                          "estado": u[0]["estado"] if u else "", "desde": None, "en_linea": True}
    except Exception as e:  # noqa: BLE001
        return res, str(e)[:150] or "sin respuesta"
    return res, ""


def es_segura(d: dict, contado: datetime | None = None) -> bool:
    """¿Está instalada de verdad? Un equipo recogido puede seguir anotado en un cliente retirado o suspendido y estar en el almacén."""
    return bool(d["en_linea"] or d["estado"] == "ACTIVO" or (contado and d["desde"] and d["desde"] > contado))


def cruce(cid: int) -> dict:
    """Series de un conteo que ya figuran instaladas, y las que parecen estar contadas dos veces."""
    uso, err = en_uso(con_olt=True)
    lista, vistas, repetidas, n = [], {}, [], 0
    for i in filas("SELECT i.id, i.serie, i.creado, i.producto_id, p.producto FROM iw_alm_conteo_items i JOIN productos p ON p.id=i.producto_id "
                   "WHERE i.conteo_id=:c AND i.serie<>'' ORDER BY i.id", c=cid):
        n += 1
        k = clave(i["serie"])
        if not k:
            continue
        if k in vistas:
            repetidas.append((vistas[k], i["serie"]))
        vistas.setdefault(k, i["serie"])
        if k in uso:
            d = uso[k]
            lista.append({**d, "id": int(i["id"]), "contada": i["serie"], "producto": i["producto"], "creado": i["creado"],
                          "instalada": es_segura(d, i["creado"])})
    lista.sort(key=lambda x: (not x["instalada"], x["producto"], x["contada"]))
    return {"lista": lista, "repetidas": repetidas, "error_olt": err, "series": n}


def _buscar(c, sn: str):
    """La serie en el almacén: exacta, o la única que termina igual."""
    k = clave(sn)
    if not k:
        return None
    r = c.execute(text("SELECT s.* FROM iw_alm_series s JOIN iw_alm_productos e ON e.producto_id=s.producto_id AND e.control='serie' "
                       "WHERE s.serie=:s OR s.serie LIKE :k ORDER BY s.serie=:s DESC LIMIT 3"),
                  {"s": "".join(ch for ch in sn.upper() if ch.isalnum()), "k": f"%{k}"}).mappings().all()
    if not r:
        return None
    exacta = r[0]["serie"] == "".join(ch for ch in sn.upper() if ch.isalnum())
    return r[0] if exacta or len(r) == 1 else None


def instalar(sn: str, tipo: str, tid: int, cliente: int, nombre: str, op: int) -> str:
    """El técnico puso esta serie en un cliente: sale del almacén donde figure (normalmente su móvil). Nunca interrumpe la instalación."""
    from . import kardex
    try:
        if not sn or not kardex.listo():
            return ""
        with engine.begin() as c:
            x = _buscar(c, sn)
            if not x or x["estado"] != "almacen":
                return ""
            que = "Instalación" if tipo == "venta" else "Orden"
            _mid, numero = kardex.registrar(c, "salida", {
                "origen": int(x["almacen_id"]), "referencia": f"{que} Nº {tid}" + (f" · {nombre}" if nombre else ""), "motivo": AUTO,
                "ref_tipo": tipo, "ref_id": tid, "cliente": cliente, "notas": "Salida automática al instalar el equipo"},
                [{"pid": int(x["producto_id"]), "series": [x["serie"]]}], op)
        return numero
    except Exception as e:  # noqa: BLE001
        log.warning("Almacén: la serie %s no se descontó (%s %s): %s", sn, tipo, tid, e)
        return ""


def deshacer(sn: str, tipo: str, tid: int, op: int, motivo: str) -> None:
    """Se quitó el equipo que este mismo trabajo había instalado: vuelve al stock de donde salió."""
    from . import kardex
    try:
        if not sn or not kardex.listo():
            return
        with engine.begin() as c:
            x = _buscar(c, sn)
            m = c.execute(text("SELECT m.* FROM iw_alm_movs m WHERE m.id=:m AND m.motivo=:mo AND m.ref_tipo=:t AND m.ref_id=:r AND m.estado<>'anulado' "
                               "FOR UPDATE"), {"m": x["mov_id"], "mo": AUTO, "t": tipo, "r": tid}).mappings().first() if x else None
            if m:
                kardex._anular(c, m, op, motivo)
    except Exception as e:  # noqa: BLE001
        log.warning("Almacén: la serie %s no volvió al stock (%s %s): %s", sn, tipo, tid, e)
