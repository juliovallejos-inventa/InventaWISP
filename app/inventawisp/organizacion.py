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
from .db import engine, fila, filas, valor

r = APIRouter()
BASE = "/erp/organizacion"
# quién puede quedar a cargo de cada rol
ARRIBA = {"jefe_ventas": ("admin_erp",), "supervisor": ("jefe_ventas",), "vendedor": ("supervisor", "jefe_ventas"),
          "jefe_planta": ("admin_erp",), "tecnico": ("jefe_planta",), "lider_cuadrilla": ("jefe_planta",), "almacenero": ("admin_erp",)}


VENTAS = ("admin_erp", "jefe_ventas", "supervisor", "vendedor")
ROLES_ASIGNABLES = ("jefe_ventas", "supervisor", "vendedor", "jefe_planta", "tecnico", "almacenero", "admin_erp")


def _jefe_que_arma(request):
    """Ficha del jefe de ventas que entra (puede nombrar jefes y armar su equipo); None si no es jefe de ventas."""
    me = vc.yo(request)
    return me if me and me["rol"] == "jefe_ventas" and vc._puede(request, "jefatura") else None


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
    roles_venta = [(k, rrhh.ROLES[k]) for k in ("jefe_ventas", "supervisor", "vendedor", "jefe_planta", "tecnico", "almacenero", "admin_erp")]
    # un jefe de ventas también nombra jefes de ventas y arma su equipo (supervisores y vendedores)
    jefe_yo = None if editar else _jefe_que_arma(request)
    gente_rol, a_cargo = gente, [x for x in gente if x["rol"] in ("admin_erp", "jefe_ventas", "supervisor", "jefe_planta")]
    if jefe_yo:
        rama = set(vc.equipo_de(int(jefe_yo["id"])))
        gente_rol = [x for x in gente if int(x["id"]) != int(jefe_yo["id"]) and (int(x["id"]) in rama or x["rol"] not in VENTAS)]
        a_cargo = [x for x in gente if int(x["id"]) in rama and x["rol"] in ("jefe_ventas", "supervisor")]
        roles_venta = roles_venta[:3]  # el jefe de ventas no nombra gente de planta
    return vc._pagina(request, "erp_organizacion.html", titulo="Administración ERP", admins=admins, jefes=jefes, sups=sups, gente=gente_rol, a_cargo=a_cargo,
                      roles_venta=roles_venta, puede_rol=editar or bool(jefe_yo), jefe_yo=jefe_yo,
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


@r.post(BASE + "/rol")
async def poner_rol(request: Request):
    """El Administrador ERP decide quién es jefe de ventas, supervisor o vendedor (y opcionalmente a cargo de quién)."""
    from . import accesos, crud
    form = await request.form()
    try:
        pid = int(form.get("pid") or 0) if str(form.get("pid") or "").isdigit() else 0
        rol = str(form.get("rol") or "")
        jefe_yo = None if vc._puede(request, "admin") else _jefe_que_arma(request)
        if not vc._puede(request, "admin") and not jefe_yo:
            raise ValueError("Solo el Administrador ERP o un jefe de ventas asignan roles de ventas")
        p = fila("SELECT id, nombre, rol, jefe_id, operador_id FROM iw_crm_personal WHERE id=:i AND interno=0 AND activo=1", i=pid)
        if not p:
            raise ValueError("Elige a la persona")
        if rol not in ROLES_ASIGNABLES or (rol in ("jefe_planta", "tecnico", "almacenero") and not vc._puede(request, "admin")):
            raise ValueError("Elige el rol")
        jefe = int(form.get("jefe_id")) if str(form.get("jefe_id") or "").isdigit() else None
        if jefe_yo:
            rama = set(vc.equipo_de(int(jefe_yo["id"])))
            if rol == "admin_erp":
                raise ValueError("Solo el Administrador ERP nombra administradores")
            if pid == int(jefe_yo["id"]) or (pid not in rama and p["rol"] in VENTAS):
                raise ValueError(f"{p['nombre']} pertenece a otra organización de ventas")
            if rol == "jefe_ventas":
                jefe = int(jefe_yo["jefe_id"]) if jefe_yo.get("jefe_id") else None  # queda al mismo nivel que quien lo nombra
            elif not jefe or jefe not in rama:
                jefe = int(jefe_yo["id"])  # su equipo queda a su cargo
        if jefe:
            j = fila("SELECT id, nombre, rol FROM iw_crm_personal WHERE id=:i AND interno=0 AND activo=1", i=jefe)
            if not j or (rol in ARRIBA and j["rol"] not in ARRIBA[rol]):
                raise ValueError("A un " + rrhh.ROLES[rol].lower() + " lo tiene a cargo un " + " o ".join(rrhh.ROLES[x].lower() for x in ARRIBA.get(rol, ())))
            if jefe == pid or jefe in vc.equipo_de(pid):
                raise ValueError(f"{j['nombre']} está debajo de {p['nombre']}: no puede ser su jefe")
        else:
            # se conserva el jefe actual si sigue siendo válido para el rol nuevo
            actual = fila("SELECT rol FROM iw_crm_personal WHERE id=:i", i=p["jefe_id"]) if p["jefe_id"] else None
            jefe = p["jefe_id"] if actual and rol in ARRIBA and actual["rol"] in ARRIBA[rol] else None
        with engine.begin() as c:
            c.execute(text("UPDATE iw_crm_personal SET rol=:r, jefe_id=:j WHERE id=:i"), {"r": rol, "j": jefe, "i": pid})
            if p["operador_id"]:
                c.execute(text("UPDATE iw_erp_acceso SET perfil=:r WHERE login_id=:l AND solo_erp=1"), {"r": rol, "l": p["operador_id"]})
        if p["operador_id"] and int(p["operador_id"]) != 1:
            lid = int(p["operador_id"])
            if valor("SELECT solo_erp FROM iw_erp_acceso WHERE login_id=:l", l=lid):
                # usuario «Solo ERP»: sus permisos son exactamente los de su rol (si baja de rol, pierde los de antes)
                with engine.begin() as c:
                    c.execute(text("UPDATE login SET acceso=:a WHERE id=:i"), {"a": accesos._acceso_php(rol), "i": lid})
                from . import acceso
                acceso.olvidar(lid)
                from . import roles_permisos
                roles_permisos.revisar(lid, enlazar=True)
            else:  # operador de MikroWISP: se agregan los del ERP sin quitarle nada
                accesos.sumar_permisos(lid, rol)
            accesos.olvidar(int(p["operador_id"]))
        crud.log(0, vc._op(request), f"Administración ERP: {p['nombre']} pasa a {rrhh.ROLES[rol]} (antes {rrhh.ROLES.get(p['rol'] or '', 'sin rol')})")
    except ValueError as e:
        return vc._ir(BASE, error=str(e))
    return vc._ir(BASE, ok=f"{p['nombre']} ahora es {rrhh.ROLES[rol]}" + ("" if p["operador_id"] else ". Aún no tiene usuario del sistema: créalo en ERP › Personal › Accesos"))
