"""Almacén › Trabajos realizados (Julio 19/12/2026): solo lectura.

Almacén revisa lo que hicieron los técnicos (antes lo veía por las fotos de Telegram): cada instalación y cada orden
cerrada, con el técnico, la fecha, los materiales liquidados (router, roseta, jumper…), las fotos y la nota de cierre.
Así ve, por ejemplo, si en una avería solo se cambió el equipo. Permiso: almacen/trabajos/menu (Almacén y admin).
"""
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Request

from . import fotos, kardex
from .db import filas

r = APIRouter()
PERMISO = "almacen/trabajos/menu"
TIPOS = {"instalacion": "Instalaciones", "averia": "Averías", "cambio_equipo": "Cambios de equipo", "mantenimiento": "Mantenimientos",
         "planta_externa": "Planta externa", "planta_interna": "Planta interna", "recojo": "Recojos", "otro": "Otros"}


def puede(request) -> bool:
    from . import acceso
    op = getattr(request.state, "op", None)
    return bool(op) and (acceso.es_libre(op) or acceso.puede_permiso(op, PERMISO))


def _dia(s, defecto: date) -> date:
    try:
        return datetime.strptime(str(s or ""), "%Y-%m-%d").date()
    except ValueError:
        return defecto


def _limpia(sn) -> str:
    return "".join(ch for ch in str(sn or "").upper() if ch.isalnum())


def series_instaladas(ventas: list[dict]) -> dict[int, str]:
    """{venta: serie del equipo que se instaló} (Julio 28/12/2026), para verla como en las averías.

    Sale de la serie anotada en el servicio de la venta y, si no la tiene, de su ONU en InventaOLT: solo si es una sola y se autorizó
    cerca del día de la instalación. Si una orden posterior cambió el equipo, se vuelve a la serie que se retiró, que es la que
    se instaló. Si no se conoce, la venta no sale en el resultado: nunca se supone."""
    ventas = [v for v in ventas if int(v.get("servicio_id") or 0)]
    if not ventas:
        return {}
    sids = ",".join(str(x) for x in sorted({int(v["servicio_id"]) for v in ventas}))
    anotada = {int(x["id"]): _limpia(x["onu_sn"]) for x in filas(f"SELECT id, onu_sn FROM tblservicios WHERE id IN ({sids})")}
    en_olt: dict[int, list] = {}
    if any(not anotada.get(int(v["servicio_id"])) for v in ventas):  # InventaOLT solo se consulta si falta alguna
        from . import olt
        try:
            for o in olt.datos()["onus"]:
                en_olt.setdefault(int(o.get("servicio_id") or 0), []).append(o)
        except Exception:  # noqa: BLE001  sin InventaOLT la página igual abre: esas series salen como no registradas
            pass
    cids = ",".join(str(x) for x in sorted({int(v["cliente_id"] or 0) for v in ventas}))
    cambios: dict[int, list] = {}
    for o in filas("SELECT cliente_id, onu_vieja, onu_nueva, reemplazado FROM iw_erp_ordenes WHERE onu_nueva<>'' AND reemplazado IS NOT NULL "
                   f"AND cliente_id IN ({cids}) ORDER BY reemplazado DESC, id DESC"):
        cambios.setdefault(int(o["cliente_id"]), []).append(o)
    res = {}
    for v in ventas:
        sid, ins = int(v["servicio_id"]), v["instalado"]
        sn = anotada.get(sid) or ""
        onus = en_olt.get(sid) or []
        if not sn and len(onus) == 1:
            try:
                aut = datetime.fromisoformat(str(onus[0].get("fecha_aut") or "")).date()
                if abs((aut - ins.date()).days) <= 2:
                    sn = _limpia(onus[0].get("sn"))
            except ValueError:
                pass
        for o in cambios.get(int(v["cliente_id"] or 0), []) if sn else []:  # del cambio más nuevo al más viejo
            if o["reemplazado"] > ins and _limpia(o["onu_nueva"]) == sn:
                sn = _limpia(o["onu_vieja"])
        if sn:
            res[int(v["id"])] = sn
    return res


@r.get("/almacen/trabajos")
def trabajos(request: Request):
    from . import ordenes, ventas_campo as vc
    from .main import pagina
    q = request.query_params
    hoy = date.today()
    desde, hasta = _dia(q.get("desde"), hoy - timedelta(days=6)), _dia(q.get("hasta"), hoy)
    tipo = q.get("tipo") if q.get("tipo") in TIPOS else ""
    tec = int(q.get("tec")) if str(q.get("tec") or "").isdigit() else 0
    solo_sin = q.get("sin") == "1"
    clase, _, num = str(q.get("ver") or "").partition("-")  # ?ver=venta-3379: un solo trabajo, desde su vale (Julio 29/12)
    uno = int(num) if clase in ("venta", "orden") and num.isdigit() else 0
    if uno:
        tipo, tec, solo_sin = "", 0, False
    d1, d2 = datetime.combine(desde, datetime.min.time()), datetime.combine(hasta + timedelta(days=1), datetime.min.time())
    items = []
    if (clase == "venta") if uno else tipo in ("", "instalacion"):
        ventas = filas(vc.SELECT + ("WHERE v.id=:i" if uno else "WHERE v.estado='instalada' AND v.tecnico_id IS NOT NULL AND v.instalado>=:a AND v.instalado<:b"
                       + (" AND v.tecnico_id=:t" if tec else "") + " ORDER BY v.instalado DESC LIMIT 300"), a=d1, b=d2, t=tec, i=uno)
        series = series_instaladas([v for v in ventas if v["instalado"]])
        for v in ventas:
            items.append({"clase": "venta", "id": int(v["id"]), "tipo": "instalacion", "tipo_txt": "Instalación", "fecha": v["instalado"],
                          "tecnico": ", ".join(x for x in (v.get("ntecnico") or "", vc._cuad(v["ncuadrilla"]) if v.get("ncuadrilla") else "") if x),
                          "cliente": v["nombre"] or "", "cliente_id": int(v["cliente_id"] or 0), "direccion": v.get("direccion") or "",
                          "detalle": " · ".join(x for x in (v.get("nplan") or "", (v.get("nota") or "")[:200]) if x), "cierre": "",
                          "serie": series.get(int(v["id"]), ""), "abierto": v["estado"] != "instalada",
                          "url": f"/erp/campo/{v['id']}"})
    if (clase == "orden") if uno else tipo != "instalacion":
        cond = "o.id=:i" if uno else "o.estado='cerrada' AND o.cerrado>=:a AND o.cerrado<:b" + (" AND o.tipo=:ti" if tipo else "") + (" AND t.operador_id=:t" if tec else "")
        for o in filas(ordenes.SELECT + "WHERE " + cond + " ORDER BY o.cerrado DESC LIMIT 300", a=d1, b=d2, ti=tipo, t=tec, i=uno):
            items.append({"clase": "orden", "id": int(o["id"]), "tipo": o["tipo"], "abierto": o["estado"] != "cerrada", "tipo_txt": ordenes.TIPOS.get(o["tipo"], o["tipo"]),
                          "fecha": o["cerrado"], "tecnico": o["ntecnico"] or "", "cliente": o["nombre"] or "", "cliente_id": int(o["cliente_id"] or 0),
                          "direccion": o["direccion"] or "", "codigo": o.get("codigo") or "",
                          "detalle": (o["detalle"] or "")[:400], "cierre": o["nota_cierre"] or "",
                          "equipo": f"{o['onu_vieja']} → {o['onu_nueva']}" if o.get("onu_nueva") else ""})
    items.sort(key=lambda x: x["fecha"] or datetime.min, reverse=True)
    fv = fotos.de("venta", [x["id"] for x in items if x["clase"] == "venta"])
    fo = fotos.de("orden", [x["id"] for x in items if x["clase"] == "orden"])
    for x in items:
        x["fotos"] = (fv if x["clase"] == "venta" else fo).get(x["id"], [])
        x["mats"] = kardex.materiales_de(x["clase"], x["id"])
    if solo_sin:
        items = [x for x in items if not x["mats"]]
    tecnicos = filas("SELECT DISTINCT l.id, l.nombre FROM login l JOIN iw_crm_personal p ON p.operador_id=l.id "
                     "WHERE p.activo=1 AND p.interno=0 AND p.rol IN ('tecnico','lider_cuadrilla','jefe_planta') ORDER BY l.nombre")
    resumen = {}
    for x in items:
        for m in x["mats"]:
            k = (m["producto"], m["unidad"])
            resumen[k] = resumen.get(k, 0) + float(m["n"] or 0)
    return pagina(request, "alm_trabajos.html", titulo="Trabajos realizados", uno=uno, items=items, tipos=TIPOS, tipo=tipo, tec=tec, tecnicos=tecnicos,
                  desde=desde, hasta=hasta, solo_sin=solo_sin, f_cats=fotos.CATEGORIAS,
                  resumen=sorted(resumen.items(), key=lambda z: -z[1]), sin_mat=sum(1 for x in items if not x["mats"]))
