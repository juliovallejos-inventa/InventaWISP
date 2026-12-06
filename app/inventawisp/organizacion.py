"""ERP › Organización de ventas: el Administrador ERP arma la escala Administrador → Jefes de ventas → Supervisores → Vendedores.

Usa el mismo «Jefe o supervisor a cargo» de ERP › Personal (iw_crm_personal.jefe_id): asignar aquí es lo mismo que
cambiarlo en la ficha. Con eso cada jefe de ventas ve en Ventas (jefatura) solo su organización, cada supervisor su
equipo y cada vendedor lo suyo; el Administrador ERP ve todo.
Permisos: crm/campo/admin edita; crm/campo/jefatura solo mira (y un jefe de ventas ve solo su rama).
"""
from datetime import date

from fastapi import APIRouter, Request
from sqlalchemy import text

from . import rrhh
from . import ventas_campo as vc
from .db import engine, fila, filas

r = APIRouter()
BASE = "/erp/organizacion"
# quién puede quedar a cargo de cada rol
ARRIBA = {"jefe_ventas": ("admin_erp",), "supervisor": ("jefe_ventas",), "vendedor": ("supervisor", "jefe_ventas")}


def _gente():
    return filas("SELECT p.id, p.nombre, p.dni, p.rol, p.jefe_id, p.grupo_id, p.operador_id, g.nombre nequipo FROM iw_crm_personal p "
                 "LEFT JOIN iw_rrhh_grupos g ON g.id=p.grupo_id WHERE p.interno=0 AND p.activo=1 ORDER BY p.nombre")


@r.get(BASE)
def ver(request: Request):
    vc.tablas()
    gente = _gente()
    por_id = {int(x["id"]): x for x in gente}
    hijos: dict[int, list] = {}
    for x in gente:
        if x["jefe_id"] and int(x["jefe_id"]) in por_id:
            hijos.setdefault(int(x["jefe_id"]), []).append(x)
    # ventas del mes por vendedor (instaladas y abiertas) para dar una idea del tamaño de cada rama
    ini = date.today().replace(day=1)
    inst, abiertas = {}, {}
    for x in filas("SELECT vendedor_id, SUM(estado='instalada' AND instalado>=:d) i, SUM(estado IN ('prospecto','preventa','asignada','en_curso','reprogramada')) a "
                   "FROM iw_erp_ventas WHERE vendedor_id IS NOT NULL GROUP BY vendedor_id", d=ini):
        inst[int(x["vendedor_id"])], abiertas[int(x["vendedor_id"])] = int(x["i"] or 0), int(x["a"] or 0)

    def rama(pid):
        ids = vc.equipo_de(pid)
        return {"vendedores": sum(1 for i in ids if i in por_id and por_id[i]["rol"] == "vendedor"),
                "inst": sum(inst.get(i, 0) for i in ids), "abiertas": sum(abiertas.get(i, 0) for i in ids)}

    for x in gente:
        x["rol_txt"] = rrhh.ROLES.get(x["rol"] or "", "Sin rol")
        x["hijos"] = hijos.get(int(x["id"]), [])
        if x["rol"] in ("admin_erp", "jefe_ventas", "supervisor"):
            x.update(rama(int(x["id"])))
    admins = [x for x in gente if x["rol"] == "admin_erp"]
    jefes = [x for x in gente if x["rol"] == "jefe_ventas"]
    sups = [x for x in gente if x["rol"] == "supervisor"]
    editar = vc._puede(request, "admin")
    if not editar and not vc.ve_todo(request):
        me = vc.yo(request)
        mios = set(vc.equipo_de(int(me["id"]))) if me else set()
        jefes = [x for x in jefes if int(x["id"]) in mios]
        sups = [x for x in sups if int(x["id"]) in mios]
        admins = []
    sueltos = {
        "jefes": [x for x in jefes if not (x["jefe_id"] and por_id.get(int(x["jefe_id"]), {}).get("rol") == "admin_erp")],
        "sups": [x for x in sups if not (x["jefe_id"] and por_id.get(int(x["jefe_id"]), {}).get("rol") == "jefe_ventas")],
        "vend": [x for x in gente if x["rol"] == "vendedor" and not x["jefe_id"] and not x["grupo_id"]],
    }
    opciones = {rol: [x for x in gente if x["rol"] in arriba] for rol, arriba in ARRIBA.items()}
    return vc._pagina(request, "erp_organizacion.html", titulo="Organización de ventas", admins=admins, jefes=jefes, sups=sups,
                      sueltos=sueltos, opciones=opciones, editar=editar, por_id=por_id, mes=f"{ini:%m/%Y}", roles=rrhh.ROLES)


@r.post(BASE + "/asignar")
async def asignar(request: Request):
    form = await request.form()
    try:
        pid = int(form.get("pid") or 0)
        jefe = int(form.get("jefe_id") or 0) or None
        p = fila("SELECT id, nombre, rol FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
        if not p:
            raise ValueError("La persona no existe")
        if jefe:
            j = fila("SELECT id, nombre, rol FROM iw_crm_personal WHERE id=:i AND interno=0 AND activo=1", i=jefe)
            if not j:
                raise ValueError("El jefe elegido no existe o está inactivo")
            if jefe in vc.equipo_de(pid):
                raise ValueError(f"{j['nombre']} está debajo de {p['nombre']}: no puede ser su jefe")
            if p["rol"] in ARRIBA and j["rol"] not in ARRIBA[p["rol"]]:
                raise ValueError(f"A un {rrhh.ROLES.get(p['rol'], p['rol']).lower()} lo tiene a cargo un "
                                 + " o ".join(rrhh.ROLES[x].lower() for x in ARRIBA[p["rol"]]))
        with engine.begin() as c:
            c.execute(text("UPDATE iw_crm_personal SET jefe_id=:j WHERE id=:i"), {"j": jefe, "i": pid})
    except ValueError as e:
        return vc._ir(BASE, error=str(e))
    return vc._ir(BASE, ok=f"{p['nombre']}: " + (f"a cargo de {j['nombre']}" if jefe else "sin jefe asignado"))
