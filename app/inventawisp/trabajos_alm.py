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
    d1, d2 = datetime.combine(desde, datetime.min.time()), datetime.combine(hasta + timedelta(days=1), datetime.min.time())
    items = []
    if tipo in ("", "instalacion"):
        for v in filas(vc.SELECT + "WHERE v.estado='instalada' AND v.tecnico_id IS NOT NULL AND v.instalado>=:a AND v.instalado<:b"
                       + (" AND v.tecnico_id=:t" if tec else "") + " ORDER BY v.instalado DESC LIMIT 300", a=d1, b=d2, t=tec):
            items.append({"clase": "venta", "id": int(v["id"]), "tipo": "instalacion", "tipo_txt": "Instalación", "fecha": v["instalado"],
                          "tecnico": ", ".join(x for x in (v.get("ntecnico") or "", vc._cuad(v["ncuadrilla"]) if v.get("ncuadrilla") else "") if x),
                          "cliente": v["nombre"] or "", "cliente_id": int(v["cliente_id"] or 0), "direccion": v.get("direccion") or "",
                          "detalle": " · ".join(x for x in (v.get("nplan") or "", (v.get("nota") or "")[:200]) if x), "cierre": "",
                          "url": f"/erp/campo/{v['id']}"})
    if tipo != "instalacion":
        cond = "o.estado='cerrada' AND o.cerrado>=:a AND o.cerrado<:b" + (" AND o.tipo=:ti" if tipo else "") + (" AND t.operador_id=:t" if tec else "")
        for o in filas(ordenes.SELECT + "WHERE " + cond + " ORDER BY o.cerrado DESC LIMIT 300", a=d1, b=d2, ti=tipo, t=tec):
            items.append({"clase": "orden", "id": int(o["id"]), "tipo": o["tipo"], "tipo_txt": ordenes.TIPOS.get(o["tipo"], o["tipo"]),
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
    return pagina(request, "alm_trabajos.html", titulo="Trabajos realizados", items=items, tipos=TIPOS, tipo=tipo, tec=tec, tecnicos=tecnicos,
                  desde=desde, hasta=hasta, solo_sin=solo_sin, f_cats=fotos.CATEGORIAS,
                  resumen=sorted(resumen.items(), key=lambda z: -z[1]), sin_mat=sum(1 for x in items if not x["mats"]))
