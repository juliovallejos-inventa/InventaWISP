"""ERP › Personal › Acceso al sistema: usuario y contraseña para el personal, con permisos solo del ERP.

- El usuario es un operador más de la tabla `login` (la misma de MikroWISP): usuario = DNI, contraseña inicial = DNI.
  La contraseña se guarda con bcrypt en iw_operador_clave, como la de cualquier operador de Inventa ISP.
- Los permisos salen del rol que la persona tiene en Personal (PERFILES); después se ajustan como siempre en
  Ajustes › Gestión personal.
- «Solo ERP» (iw_erp_acceso.solo_erp): el usuario no puede abrir nada fuera de /erp; al entrar va directo a su pantalla.
- En su primer ingreso debe cambiar la contraseña (iw_erp_acceso.cambiar_clave) antes de hacer cualquier otra cosa.
- Si la persona se desactiva en Personal, su usuario queda deshabilitado (y se habilita al reactivarla).
"""
import time
from urllib.parse import quote

import bcrypt
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

from . import crud, permisos
from .db import engine, fila, filas, valor

r = APIRouter()
_LISTO = False

_VENTAS = ["crm/campo/vendedor"]  # el vendedor no ve Personal (Administración); su equipo lo llena el supervisor
_SUPERVISOR = _VENTAS + ["crm/personal/menu", "crm/personal/nuevo", "crm/campo/supervisor", "crm/personal/editar", "crm/equipos/menu",
                         "crm/equipos/editar", "crm/zonas/menu", "crm/rutas/menu",
                         "crm/rutas/editar", "crm/asistencia/menu", "crm/asistencia/marcar", "crm/rendimiento/menu",
                         "clientes/usuarios/menu", "clientes/usuarios/buscador", "clientes/usuarios/editar"]  # Julio 18/12: abre la ficha de los clientes; guardar pide editarsave
# Julio 20/12: clientes corporativos (proformas, documentos) los manejan admin, jefe de ventas y coordinador
_CORPORATIVO = ["corporativo/clientes/menu", "corporativo/clientes/editar", "corporativo/documentos/ver", "corporativo/documentos/editar",
                "crm/proformas/crear"]  # Empresas del grupo: solo administradores (Julio 20/12)
COORDINADOR_ERP = [
    "clientes/usuarios/menu", "clientes/usuarios/nuevo", "clientes/usuarios/editar", "clientes/usuarios/editarsave",
    "clientes/usuarios/activar", "clientes/usuarios/retirar", "clientes/usuarios/buscador",
    "clientes/contratos/menu", "clientes/contratos/nuevo", "clientes/contratos/editar",
    "clientes/servicios/nuevo-servicio", "clientes/servicios/editar-servicio",
    "clientes/facturacion/pagar-factura",  # solo registrar el pago desde la ficha del cliente
    "clientes/soporte/nuevo-soporte", "clientes/soporte/editar-soporte", "clientes/soporte/cerrar-soporte",
    "clientes/email/nuevo-correo", "clientes/email/reenviar-correo", "clientes/email/nuevo-sms", "clientes/email/reenviar-sms",
    "clientes/contrato/nuevo", "clientes/contrato/editar", "clientes/doc/nuevo-documento", "clientes/doc/editar-documento", "clientes/doc/nuevo-nota",
    "clientes/mapa",
    "clientes/instalaciones/menu", "clientes/instalaciones/nuevo-instalacion", "clientes/instalaciones/editar-registro-instalacion",
    "clientes/instalaciones/aceptar-instalacion", "clientes/instalaciones/materiales-instalacion", "clientes/instalaciones/alta-instalacion",
    "clientes/instalaciones/editar-instalacion",
    "clientes/correo/menu", "clientes/correo/nuevo-correo-masivo",
    "servicios/internet/menu",
    "gestion_red/inventaolt/menu", "gestion_red/nap/menu",
    "corporativo/clientes/menu", "corporativo/clientes/editar", "corporativo/documentos/ver", "corporativo/documentos/editar",
    "tareas/nuevo", "tareas/editar",
    "almacen/categorias/menu", "almacen/productos/menu", "almacen/trabajos/menu",
    "soporte/menu", "soporte/nuevo", "soporte/editar", "soporte/cerrar",
    "sms/menu", "sms/nuevo", "sms/reenviar",
    "crm/campo/vendedor", "crm/comisiones/ver", "crm/comisiones/gestion", "crm/proformas/crear", "crm/rendimiento/menu",
    "crm/campo/validar", "crm/campo/asignar", "crm/campo/anular", "crm/campo/ordenes", "crm/zonas/menu", "crm/zonas/editar",
    "widget/soporte", "widget/online", "widget-not/soporte", "widget-not/general", "widget-not/telegram",
]
PERFILES = {
    "vendedor": _VENTAS,
    "supervisor": _SUPERVISOR + ["crm/comisiones/ver"],
    "jefe_ventas": _SUPERVISOR + ["crm/comisiones/config", "crm/comisiones/ver", "crm/campo/jefatura", "crm/ventas/menu", "crm/kpi/menu", "crm/personal/brevete",
                                   "crm/reportes/menu", "crm/reportes/exportar", "crm/rendimiento/exportar"] + _CORPORATIVO,
    # Coordinador ERP (Julio 21/12): lo operativo (clientes, servicios, ventas, órdenes a planta, recojos, activaciones,
    # registrar pagos desde la ficha, SMS y correos) y en el ERP lo suyo como vendedor. Sin Finanzas, cobranza, Personal,
    # RRHH, KPI generales ni Ajustes. Almacén e InventaOLT solo para ver.
    "coordinador": COORDINADOR_ERP,
    "administrativo": ["crm/personal/menu"],
    # Administrador ERP: todo el ERP (todas las llaves de la sección ERP de Gestión personal)
    "admin_erp": ["/".join(ruta) for nombre, grupos in permisos.SECCIONES if nombre == "ERP" for _, items in grupos for ruta, _ in items if ruta[0] == "crm"],
    # Julio 18/12: Recursos humanos — todo el personal (fichas, cuenta de pago, brevetes), asistencia y ausencias, rendimiento
    "rrhh": ["crm/rrhh/menu", "crm/rrhh/ausencias", "crm/personal/menu", "crm/personal/nuevo", "crm/personal/editar", "crm/personal/brevete",
             "crm/personal/exportar", "crm/personal/tipos", "crm/personal/pago", "crm/equipos/menu", "crm/asistencia/menu", "crm/asistencia/marcar",
             "crm/rendimiento/menu", "crm/rendimiento/exportar",
             "crm/rrhh_docs/ver", "crm/rrhh_docs/subir", "crm/rrhh_docs/ajustes", "crm/boletas/ver", "crm/boletas/subir"],
    "tecnico": ["crm/campo/tecnico"], "lider_cuadrilla": ["crm/campo/tecnico"], "otro": [],
    # jefe de planta: registra y edita a sus técnicos; en Personal solo ve a los que tiene a cargo y los que él registró
    # (Julio 12/12) también arma cuadrillas y ve/marca asistencia de su personal; rutas no
    "jefe_planta": ["clientes/usuarios/menu", "clientes/usuarios/buscador", "clientes/usuarios/editar",  # Julio 18/12: busca y ve la ficha, sin la lista
                    "crm/campo/planta", "crm/campo/tecnico", "crm/equipos/menu", "crm/equipos/editar", "crm/personal/menu", "crm/personal/nuevo",
                    "crm/personal/editar", "crm/asistencia/menu", "crm/asistencia/marcar", "crm/personal/brevete", "crm/zonas/menu", "crm/zonas/editar",
                    "corporativo/clientes/menu", "corporativo/documentos/ver", "crm/proformas/crear"],  # Julio 20/12: ve corporativos (sin editar) y hace sus proformas
    # Almacenero: Almacén completo y Carros (sin las acciones de sistema de Carros: ajustes, respaldos, actualizar, importar)
    "almacenero": ["almacen/" + g + "/" + a for g in ("categorias", "productos") for a in ("menu", "nuevo", "editar", "eliminar")] + ["almacen/trabajos/menu"]
                  + ["modulos/carros/" + k.replace(".", "_") for _, its in permisos.CARROS for k, _ in its
                     if k not in ("settings.manage", "system.manage", "backups.manage", "system.update", "admin.access", "data.import")],
}
ETIQUETAS = {"crm/campo/vendedor": "Vendedor (sus ventas)", "crm/campo/supervisor": "Supervisor (su equipo)", "crm/campo/jefatura": "Todas las ventas",
             "crm/campo/validar": "Validar", "crm/campo/tecnico": "Agenda del técnico", "crm/campo/admin": "Administrador ERP", "crm/campo/planta": "Jefatura de planta", "crm/campo/ordenes": "Órdenes de trabajo", "crm/campo/asignar": "Asignar técnico", "crm/campo/anular": "Anular",
             "crm/personal/menu": "Ver personal", "crm/personal/brevete": "Ver brevetes", "clientes/instalaciones/menu": "Clientes › Instalaciones", "clientes/contratos/menu": "Clientes › Contratos", "crm/personal/nuevo": "Registrar personal", "crm/personal/editar": "Editar personal",
             "crm/equipos/menu": "Equipos", "crm/equipos/editar": "Crear equipos", "crm/zonas/menu": "Zonas", "crm/zonas/editar": "Crear zonas",
             "crm/rutas/menu": "Ruta semanal", "crm/rutas/editar": "Armar ruta", "crm/asistencia/menu": "Asistencia",
             "crm/asistencia/marcar": "Marcar asistencia", "crm/ventas/menu": "Reportes de ventas", "crm/kpi/menu": "KPI clientes", "crm/rendimiento/menu": "Rendimiento de vendedores", "crm/rrhh/menu": "Panel de RRHH", "crm/rrhh/ausencias": "Vacaciones y ausencias",
             "almacen/productos/menu": "Almacén", "modulos/carros/dashboard_view": "Carros"}
# Tipos de operador «Solo ERP» (Ajustes › Gestión personal › Tipo de Operador)
TIPOS_ERP = [("admin_erp", "Administrador ERP"), ("vendedor", "Vendedor ERP"), ("supervisor", "Supervisor ERP"), ("jefe_ventas", "Jefe de ventas ERP"),
             ("coordinador", "Coordinación ERP"), ("jefe_planta", "Jefe de planta ERP"), ("tecnico", "Técnico ERP"), ("almacenero", "Almacenero ERP"), ("rrhh", "RRHH ERP")]
# pantalla de inicio según rol
INICIO = {"admin_erp": "/erp/organizacion", "vendedor": "/erp/vendedor", "supervisor": "/erp/supervisor", "jefe_ventas": "/erp/jefatura", "coordinador": "/erp/ordenes", "almacenero": "/almacen", "rrhh": "/erp/rrhh",
          "tecnico": "/erp/tecnico", "lider_cuadrilla": "/erp/tecnico", "jefe_planta": "/erp/planta"}
LIBRES_SOLO_ERP = ("/erp", "/salir", "/static", "/logo/", "/favicon", "/tema", "/mi-cuenta")  # Julio 18/12: todos editan su perfil y su clave
_cache: dict[int, tuple[float, dict | None]] = {}


def tablas():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_erp_acceso (login_id INT PRIMARY KEY, personal_id INT NULL, "
                       "solo_erp TINYINT NOT NULL DEFAULT 1, cambiar_clave TINYINT NOT NULL DEFAULT 1, "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP, creado_por INT NOT NULL DEFAULT 0, KEY p (personal_id))"))
        # DNI del operador (Ajustes › Gestión personal): lo enlaza con su ficha de ERP › Personal
        c.execute(text("ALTER TABLE iw_erp_acceso ADD COLUMN IF NOT EXISTS dni VARCHAR(20) NOT NULL DEFAULT ''"))
        c.execute(text("ALTER TABLE iw_erp_acceso ADD COLUMN IF NOT EXISTS perfil VARCHAR(20) NOT NULL DEFAULT ''"))
    _LISTO = True


def estado(login_id: int) -> dict | None:
    """{'solo_erp', 'cambiar_clave', 'inicio'} del usuario, o None si es un operador normal (caché de 30 s)."""
    t = _cache.get(login_id)
    if t and time.time() - t[0] < 30:
        return t[1]
    tablas()
    x = fila("SELECT a.solo_erp, a.cambiar_clave, COALESCE(NULLIF(a.perfil, ''), p.rol) rol FROM iw_erp_acceso a LEFT JOIN iw_crm_personal p ON p.operador_id=a.login_id "
             "WHERE a.login_id=:i", i=login_id)
    d = None
    if x:
        d = {"solo_erp": bool(x["solo_erp"]), "cambiar_clave": bool(x["cambiar_clave"]), "inicio": INICIO.get(x["rol"] or "", "/erp/personal")}
    _cache[login_id] = (time.time(), d)
    return d


def olvidar(login_id: int | None = None):
    if login_id is None:
        _cache.clear()
    else:
        _cache.pop(int(login_id), None)


REFRESCO_TECNICOS = 60  # segundos sin actividad (Julio 30/12)
_tecnico: dict[int, tuple[float, bool]] = {}


def segundos_refresco(request, op) -> int:
    """Las pantallas de los técnicos se vuelven a cargar solas tras 1 minuto sin actividad (static/refresco.js); 0 = no.
    Solo páginas abiertas con GET: recargar la respuesta de un envío lo repetiría."""
    if not op or request.method != "GET" or request.query_params.get("modal") == "1":
        return 0
    lid = int(op.get("id") or 0)
    t = _tecnico.get(lid)
    if not t or time.time() - t[0] > 60:
        try:
            tablas()
            es = bool(valor("SELECT COUNT(*) FROM login l LEFT JOIN iw_erp_acceso a ON a.login_id=l.id "
                            "LEFT JOIN iw_crm_personal p ON p.operador_id=l.id AND p.interno=0 "
                            "WHERE l.id=:i AND COALESCE(NULLIF(a.perfil, ''), p.rol) IN ('tecnico','lider_cuadrilla')", i=lid))
        except Exception:  # noqa: BLE001  (el refresco nunca impide abrir una pantalla)
            es = False
        t = _tecnico[lid] = (time.time(), es)
    return REFRESCO_TECNICOS if t[1] else 0


def guardia(request, op) -> RedirectResponse | None:
    """Middleware: cambio de clave obligatorio y usuarios que solo entran al ERP."""
    if not op or int(op.get("id") or 0) == 1:
        return None
    try:
        e = estado(int(op["id"]))
    except Exception:  # noqa: BLE001  (tablas aún no creadas, base caída…): no se bloquea por esto
        return None
    if not e:
        return None
    ruta = request.url.path
    if e["cambiar_clave"] and not viendo_como(request) and not ruta.startswith(("/erp/mi-clave", "/salir", "/static", "/logo/", "/favicon")):
        return RedirectResponse("/erp/mi-clave", status_code=303)
    if e["solo_erp"] and not ruta.startswith(LIBRES_SOLO_ERP) and not _fuera_permitido(op, request.method, ruta):
        return RedirectResponse(e["inicio"], status_code=303)
    return None


def _fuera_permitido(op, metodo: str, ruta: str) -> bool:
    """Usuario «Solo ERP» fuera de /erp: solo pantallas que tienen permiso propio y que le marcaron
    (p. ej. Almacén o Carros del almacenero, Instalaciones del coordinador). El Inicio general no."""
    from . import acceso
    if ruta in ("", "/"):
        return False
    # listas de MikroWISP que no piden permiso propio para verlas: se abren si tiene alguna de sus acciones
    if metodo in ("GET", "HEAD") and ruta in _LISTAS_SIN_REGLA:
        return any(acceso.puede_permiso(op, p) for p in _LISTAS_SIN_REGLA[ruta])
    perms = acceso.regla("GET" if metodo == "HEAD" else metodo, ruta)
    return perms is not None and acceso.puede(op, metodo, ruta)


_LISTAS_SIN_REGLA = {"/tareas": ["tareas/nuevo", "tareas/editar", "tareas/eliminar"]}


def menu_de(op, menu: list) -> list:
    """Para un usuario solo ERP, el menú lateral muestra solo la sección ERP."""
    if not op or int(op.get("id") or 0) == 1:
        return menu
    try:
        e = estado(int(op["id"]))
    except Exception:  # noqa: BLE001
        return menu
    if not (e and e["solo_erp"]):
        return menu
    # Solo ERP: la sección ERP y, de las demás, solo las pantallas que sus permisos le abren
    out = []
    for m in menu:
        if m["nombre"] == "ERP":
            out.append(m)
        elif m.get("subs"):
            subs = [s for s in m["subs"] if s[1] and not s[1].startswith("#") and _fuera_permitido(op, "GET", s[1].split("?")[0])]
            if subs:
                out.append({**m, "subs": subs})
        elif m.get("url") and _fuera_permitido(op, "GET", m["url"]):
            out.append(m)
    return out


# ---------------------------------------------------------------- crear accesos
def _acceso_php(rol: str) -> str:
    from . import roles_permisos
    del_rol = roles_permisos.acceso_de_perfil(rol or "")  # rol editado en Gestión personal › Roles y permisos
    if del_rol:
        return del_rol
    return permisos.guardar("", {permisos.campo(tuple(p.split("/"))): "on" for p in PERFILES.get(rol or "", [])})


def _hash(clave: str) -> str:
    return bcrypt.hashpw(clave.encode(), bcrypt.gensalt()).decode()


def crear(pid: int, por: int) -> tuple[bool, str]:
    """Crea el usuario de una persona (usuario y clave = DNI). Devuelve (creado, mensaje)."""
    tablas()
    p = fila("SELECT id, dni, nombre, rol, activo, operador_id FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
    if not p:
        return False, "La persona no existe"
    if p["operador_id"] and valor("SELECT COUNT(*) FROM login WHERE id=:i", i=p["operador_id"]):
        return False, f"{p['nombre']} ya tiene usuario"
    dni = "".join(ch for ch in (p["dni"] or "") if ch.isalnum())
    if len(dni) < 8:
        return False, f"{p['nombre']}: el DNI no es válido para usarlo como usuario"
    if not p["activo"]:
        return False, f"{p['nombre']} está inactivo"
    if valor("SELECT COUNT(*) FROM login WHERE username=:u", u=dni):
        return False, f"{p['nombre']}: ya existe un operador con el usuario {dni}"
    datos = {"nombre": p["nombre"].title()[:100], "username": dni, "correo": "", "movil": "", "fb": "", "twitter": "", "privilege": 3,
             "estado": 1, "nodo": "%%", "mail": "0", "api": "0", "comision_cobro": "0", "dia_acceso": "1,1,1,1,1,1,1",
             "inicio_acceso": "", "fin_acceso": "", "token_api": "", "acceso": _acceso_php(p["rol"]), "password": "", "chat": "0",
             "timeout": "0", "avatar": "", "color_avatar": "#348fe2", "recover": "", "new_password": "", "twofactor": ""}
    from . import crud
    datos = crud.completar("login", datos)
    with engine.begin() as c:
        lid = c.execute(text(f"INSERT INTO login ({', '.join('`' + k + '`' for k in datos)}) VALUES ({', '.join(':' + k for k in datos)})"),
                        datos).lastrowid
        c.execute(text("REPLACE INTO iw_operador_clave (login_id, hash) VALUES (:i, :h)"), {"i": lid, "h": _hash(dni)})
        c.execute(text("REPLACE INTO iw_erp_acceso (login_id, personal_id, dni, perfil, solo_erp, cambiar_clave, creado_por) VALUES (:i, :p, :d, :r, 1, 1, :o)"),
                  {"i": lid, "p": pid, "d": dni, "r": p["rol"] if p["rol"] in dict(TIPOS_ERP) else "", "o": por})
        c.execute(text("UPDATE iw_crm_personal SET operador_id=:i WHERE id=:p"), {"i": lid, "p": pid})
    crud.log(0, por, f"Acceso al sistema creado para {p['nombre']} (usuario {dni}, solo ERP)")
    olvidar(lid)
    from . import roles_permisos
    roles_permisos.revisar(lid, enlazar=True)
    return True, f"{p['nombre']}: usuario {dni}"


def restablecer(pid: int, por: int) -> str:
    tablas()
    p = fila("SELECT p.nombre, p.dni, p.operador_id FROM iw_crm_personal p JOIN iw_erp_acceso a ON a.login_id=p.operador_id WHERE p.id=:i", i=pid)
    if not p:
        raise ValueError("Esta persona no tiene un acceso creado desde Personal")
    dni = "".join(ch for ch in (p["dni"] or "") if ch.isalnum())
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_operador_clave (login_id, hash) VALUES (:i, :h)"), {"i": p["operador_id"], "h": _hash(dni)})
        c.execute(text("UPDATE iw_erp_acceso SET cambiar_clave=1 WHERE login_id=:i"), {"i": p["operador_id"]})
    from . import acceso, crud
    crud.log(0, por, f"Contraseña de {p['nombre']} restablecida al DNI")
    acceso.olvidar(int(p["operador_id"]))
    olvidar(int(p["operador_id"]))
    return f"Contraseña de {p['nombre']} restablecida: vuelve a ser su DNI y deberá cambiarla al entrar"


def al_guardar_personal(pid: int, activo: bool):
    """Persona desactivada → su usuario creado desde Personal queda deshabilitado; reactivada → habilitado.
    Si un operador ya tiene puesto el DNI de esta persona (Ajustes › Gestión personal), se enlazan."""
    tablas()
    p = fila("SELECT dni, operador_id FROM iw_crm_personal WHERE id=:i", i=pid)
    if p and not p["operador_id"] and p["dni"]:
        lid0 = valor("SELECT a.login_id FROM iw_erp_acceso a LEFT JOIN iw_crm_personal x ON x.operador_id=a.login_id "
                     "WHERE a.dni=:d AND x.id IS NULL LIMIT 1", d=p["dni"])
        if lid0:
            with engine.begin() as c:
                c.execute(text("UPDATE iw_crm_personal SET operador_id=:o WHERE id=:i"), {"o": lid0, "i": pid})
                c.execute(text("UPDATE iw_erp_acceso SET personal_id=:p WHERE login_id=:o"), {"p": pid, "o": lid0})
    # solo usuarios «Solo ERP» (personal de campo); un operador normal de MikroWISP con DNI nunca se deshabilita desde aquí
    lid = valor("SELECT a.login_id FROM iw_crm_personal p JOIN iw_erp_acceso a ON a.login_id=p.operador_id "
                "WHERE p.id=:i AND a.solo_erp=1 AND a.login_id<>1", i=pid)
    if lid:
        with engine.begin() as c:
            c.execute(text("UPDATE login SET estado=:e WHERE id=:i"), {"e": 1 if activo else 0, "i": lid})
        from . import acceso
        acceso.olvidar(int(lid))


def info(pid: int) -> dict | None:
    tablas()
    return fila("SELECT l.id, l.username, l.estado, a.solo_erp, a.cambiar_clave FROM iw_crm_personal p JOIN login l ON l.id=p.operador_id "
                "LEFT JOIN iw_erp_acceso a ON a.login_id=l.id WHERE p.id=:i", i=pid)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


@r.post("/erp/personal/{pid:int}/acceso")
async def acceso_persona(request: Request, pid: int):
    form = await request.form()
    try:
        if form.get("accion") == "restablecer":
            return _ir(f"/erp/personal/{pid}", ok=restablecer(pid, int(request.state.op["id"])))
        ok, msg = crear(pid, int(request.state.op["id"]))
        if not ok:
            raise ValueError(msg)
    except ValueError as e:
        return _ir(f"/erp/personal/{pid}", error=str(e))
    return _ir(f"/erp/personal/{pid}", ok=f"Acceso creado. {msg}, contraseña inicial: su DNI (la cambia al entrar)")


@r.post("/erp/personal/{pid:int}/acceso-equipo")
async def acceso_equipo(request: Request, pid: int):
    """Un jefe (de planta o de ventas) crea el acceso de alguien de su equipo que aún no tiene usuario, para poder
    asignarle trabajo (Julio, 07/12). Solo técnicos, líderes de cuadrilla y vendedores a su cargo."""
    from . import crm
    form = await request.form()
    volver = str(form.get("volver_acc") or "/erp/personal")
    volver = volver if volver.startswith("/") and "//" not in volver else "/erp/personal"
    sep = "&" if "?" in volver else "?"
    p = fila("SELECT id, nombre, rol, operador_id FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
    al = crm._alcance_personal(request)
    if not p or not crm._en_alcance(request, pid) or (al is not None and p["operador_id"] == int(request.state.op["id"])):
        return RedirectResponse(volver + sep + "error=" + quote("Esa persona no está a tu cargo"), status_code=303)
    if p["rol"] not in ("tecnico", "lider_cuadrilla", "vendedor"):
        return RedirectResponse(volver + sep + "error=" + quote(f"{p['nombre']} no es técnico ni vendedor: su acceso lo crea el Administrador ERP"),
                                status_code=303)
    ok, msg = crear(pid, int(request.state.op["id"]))
    if not ok:
        return RedirectResponse(volver + sep + "error=" + quote(msg), status_code=303)
    return RedirectResponse(volver + sep + "ok=" + quote(f"Acceso creado. {msg}, contraseña inicial: su DNI (la cambia al entrar)"),
                            status_code=303)


def _norm(t: str) -> list[str]:
    import unicodedata
    t = unicodedata.normalize("NFD", (t or "").upper())
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn")
    return [w for w in "".join(ch if ch.isalnum() else " " for ch in t).split() if len(w) > 1]


def sugerencias():
    """Personal activo sin usuario, con el operador existente que más se parece (por DNI = usuario o por nombre)."""
    tablas()
    gente = filas("SELECT p.id, p.dni, p.nombre, p.rol FROM iw_crm_personal p LEFT JOIN login l ON l.id=p.operador_id "
                  "WHERE p.interno=0 AND p.activo=1 AND l.id IS NULL ORDER BY p.nombre")
    libres = filas("SELECT l.id, l.username, l.nombre, l.estado FROM login l LEFT JOIN iw_crm_personal p ON p.operador_id=l.id "
                   "WHERE p.id IS NULL AND l.id<>1 ORDER BY l.estado DESC, l.nombre")
    for x in gente:
        dni = "".join(ch for ch in (x["dni"] or "") if ch.isalnum())
        tp = set(_norm(x["nombre"]))
        mejor, punt, todos = None, 0.0, 0
        for o in libres:
            if dni and o["username"].strip() == dni:
                mejor, punt, todos = o, 2.0, 1
                break
            to = set(_norm(o["nombre"])) | set(_norm(o["username"]))
            comunes = len(tp & to)
            if not comunes:
                continue
            todos += comunes == len(tp)
            sc = comunes / max(len(tp), 1) + comunes / max(len(to), 1) * 0.5 + (0.1 if int(o["estado"] or 0) == 1 else 0)
            if sc > punt:
                mejor, punt = o, sc
        x["sugerido"] = mejor["id"] if mejor and punt >= 1.0 else None
        x["seguro"] = punt >= 2.0 or (punt >= 1.0 and todos == 1)  # DNI = usuario, o un único operador con todos sus nombres
        x["dni_ok"] = len(dni) >= 8 and not valor("SELECT COUNT(*) FROM login WHERE username=:u", u=dni)
    return gente, libres


def sumar_permisos(lid: int, rol: str, solo: list[str] | None = None):
    """Agrega a un operador existente los permisos del ERP de su rol, sin quitarle nada de lo que ya tiene."""
    from . import phpser
    d = phpser.loads(valor("SELECT acceso FROM login WHERE id=:i", i=lid) or "") or {}
    if not isinstance(d, dict):
        d = {}
    for perm in (solo if solo is not None else PERFILES.get(rol or "", [])):
        cur = d
        ks = perm.split("/")
        for k in ks[:-1]:
            if not isinstance(cur.get(k), dict):
                cur[k] = {}
            cur = cur[k]
        cur[ks[-1]] = "1"
    with engine.begin() as c:
        c.execute(text("UPDATE login SET acceso=:a WHERE id=:i"), {"a": phpser.dumps(d), "i": lid})
    from . import acceso, roles_permisos
    acceso.olvidar(lid)
    roles_permisos.revisar(lid)  # si ya no coincide con su rol de permisos, queda «Personalizado»


def quitar_permisos(lid: int, perms: list[str]):
    """Apaga permisos puntuales de un operador (sin tocar los demás)."""
    from . import phpser
    d = phpser.loads(valor("SELECT acceso FROM login WHERE id=:i", i=lid) or "") or {}
    if not isinstance(d, dict):
        return
    for perm in perms:
        cur = d
        ks = perm.split("/")
        for k in ks[:-1]:
            cur = cur.get(k) if isinstance(cur, dict) else None
            if cur is None:
                break
        if isinstance(cur, dict) and ks[-1] in cur:
            cur[ks[-1]] = ""
    with engine.begin() as c:
        c.execute(text("UPDATE login SET acceso=:a WHERE id=:i"), {"a": phpser.dumps(d), "i": lid})
    from . import acceso, roles_permisos
    acceso.olvidar(lid)
    roles_permisos.revisar(lid)  # si ya no coincide con su rol de permisos, queda «Personalizado»


def limpiar_personal_vendedores() -> list[int]:
    """Una vez (1.0.20): a los vendedores se les quita Ver/Registrar personal que traía el perfil anterior."""
    lids = [int(x["lid"]) for x in filas(
        "SELECT DISTINCT l.id lid FROM login l LEFT JOIN iw_erp_acceso a ON a.login_id=l.id "
        "LEFT JOIN iw_crm_personal p ON p.operador_id=l.id "
        "WHERE l.id<>1 AND COALESCE(NULLIF(a.perfil, ''), p.rol)='vendedor'")]
    for lid in lids:
        quitar_permisos(lid, ["crm/personal/menu", "crm/personal/nuevo"])
    return lids


def personal_jefes_planta() -> list[int]:
    """Una vez (1.0.28): a los jefes de planta se les suma Registrar/Editar personal (para sus técnicos)."""
    lids = [int(x["lid"]) for x in filas(
        "SELECT DISTINCT l.id lid FROM login l LEFT JOIN iw_erp_acceso a ON a.login_id=l.id "
        "LEFT JOIN iw_crm_personal p ON p.operador_id=l.id "
        "WHERE l.id<>1 AND COALESCE(NULLIF(a.perfil, ''), p.rol)='jefe_planta'")]
    for lid in lids:
        sumar_permisos(lid, "jefe_planta")
    return lids


def supervisores_equipos() -> list[int]:
    """Una vez (1.0.61): a los supervisores se les suma Crear equipos (solo los que lideran ellos o su gente)."""
    lids = [int(x["lid"]) for x in filas(
        "SELECT DISTINCT l.id lid FROM login l LEFT JOIN iw_erp_acceso a ON a.login_id=l.id "
        "LEFT JOIN iw_crm_personal p ON p.operador_id=l.id "
        "WHERE l.id<>1 AND COALESCE(NULLIF(a.perfil, ''), p.rol)='supervisor'")]
    for lid in lids:
        sumar_permisos(lid, "supervisor")
    return lids



_PLANTA_CORP = ["corporativo/clientes/menu", "corporativo/documentos/ver", "crm/proformas/crear"]


def corporativo_roles() -> list[int]:
    """Una vez por versión de la regla (marca en iw_ajustes): a los jefes de ventas y coordinadores que ya existían se les
    suma lo corporativo (clientes, documentos, empresas del grupo) y Proformas; a los jefes de planta, ver corporativos y
    documentos y sus Proformas (Julio 20/12). Cuenta el rol de Personal o el perfil del acceso (cualquiera de los dos)."""
    clave = "mig_corp_roles2"
    if valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c=clave):
        return []

    def con_rol(roles):
        return [int(x["lid"]) for x in filas(
            "SELECT DISTINCT l.id lid FROM login l LEFT JOIN iw_erp_acceso a ON a.login_id=l.id "
            "LEFT JOIN iw_crm_personal p ON p.operador_id=l.id AND p.activo=1 "
            "WHERE l.id<>1 AND (a.perfil IN :r OR p.rol IN :r)", r=tuple(roles))]
    ventas = con_rol(("jefe_ventas", "coordinador"))
    for lid in ventas:
        sumar_permisos(lid, "", solo=_CORPORATIVO)
    planta = [x for x in con_rol(("jefe_planta",)) if x not in ventas]
    for lid in planta:
        sumar_permisos(lid, "", solo=_PLANTA_CORP)
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES (:c, :v)"),
                  {"c": clave, "v": ("ventas " + ",".join(map(str, ventas)) + " planta " + ",".join(map(str, planta)))[:250]})
    return ventas + planta


def empresas_solo_admin() -> list[int]:
    """Una vez (Julio 20/12): Empresas del grupo solo la ven los administradores (Tipo de Operador = Administrador).
    A los demás se les apaga corporativo/empresas/ver y /editar."""
    if valor("SELECT valor FROM iw_ajustes WHERE clave='mig_empresas_solo_admin'"):
        return []
    lids = [int(x["id"]) for x in filas("SELECT id FROM login WHERE id<>1 AND COALESCE(privilege, 0)<>0")]
    for lid in lids:
        quitar_permisos(lid, ["corporativo/empresas/ver", "corporativo/empresas/editar"])
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('mig_empresas_solo_admin', :v)"), {"v": ",".join(map(str, lids)) or "-"})
    return lids


@r.get("/erp/personal/accesos")
def accesos_pantalla(request: Request):
    from .main import pagina
    from .rrhh import ROLES
    gente, libres = sugerencias()
    con = filas("SELECT p.id, p.nombre, p.rol, l.username, l.estado, a.solo_erp, a.cambiar_clave FROM iw_crm_personal p "
                "JOIN login l ON l.id=p.operador_id LEFT JOIN iw_erp_acceso a ON a.login_id=l.id WHERE p.interno=0 ORDER BY p.nombre")
    return pagina(request, "erp_accesos.html", gente=gente, libres=libres, con=con, roles=ROLES,
                  perfiles={k: [ETIQUETAS.get(x, x) for x in v] for k, v in PERFILES.items()},
                  ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""))


@r.post("/erp/personal/accesos")
async def accesos_aplicar(request: Request):
    """Por cada persona: vincular a un operador existente (y sumarle los permisos del ERP de su rol) o crearle usuario nuevo."""
    tablas()
    form = await request.form()
    op = int(request.state.op["id"])
    from . import crud
    vinc, creados, fallos, usados = [], [], [], set()
    for x in filas("SELECT p.id, p.nombre, p.rol FROM iw_crm_personal p LEFT JOIN login l ON l.id=p.operador_id "
                   "WHERE p.interno=0 AND p.activo=1 AND l.id IS NULL"):
        elec = (form.get(f"a_{x['id']}") or "").strip()
        if elec == "nuevo":
            ok, msg = crear(int(x["id"]), op)
            (creados if ok else fallos).append(msg)
        elif elec.isdigit():
            lid = int(elec)
            if lid in usados or lid == 1 or valor("SELECT COUNT(*) FROM iw_crm_personal WHERE operador_id=:o", o=lid) \
                    or not valor("SELECT COUNT(*) FROM login WHERE id=:i", i=lid):
                fallos.append(f"{x['nombre']}: ese operador ya está vinculado a otra persona")
                continue
            usados.add(lid)
            with engine.begin() as c:
                c.execute(text("UPDATE iw_crm_personal SET operador_id=:o WHERE id=:p"), {"o": lid, "p": x["id"]})
            if form.get("sumar"):
                sumar_permisos(lid, x["rol"])
            u = valor("SELECT username FROM login WHERE id=:i", i=lid)
            crud.log(0, op, f"Personal {x['nombre']} vinculado al operador existente {u}")
            vinc.append(f"{x['nombre']} → {u}")
    partes = []
    if vinc:
        partes.append(f"Vinculados a operadores existentes: {len(vinc)}")
    if creados:
        partes.append(f"usuarios nuevos: {len(creados)} (usuario y contraseña inicial = DNI)")
    if fallos:
        partes.append(f"no se pudo con {len(fallos)}: " + "; ".join(fallos[:6]) + ("…" if len(fallos) > 6 else ""))
    if not partes:
        return _ir("/erp/personal/accesos", error="No elegiste nada para aplicar")
    txt = ". ".join(partes)
    return _ir("/erp/personal/accesos", **({"ok": txt} if (vinc or creados) else {"error": txt}))


# ---------------------------------------------------------------- cambio de clave obligatorio
@r.get("/erp/mi-clave")
def mi_clave(request: Request):
    from .main import pagina
    e = estado(int(request.state.op["id"])) or {}
    return pagina(request, "erp_mi_clave.html", obligatorio=e.get("cambiar_clave", False), error=request.query_params.get("error", ""),
                  ok=request.query_params.get("ok", ""))


@r.post("/erp/mi-clave")
async def mi_clave_guardar(request: Request):
    from . import seguridad
    f = await request.form()
    op = request.state.op
    antigua, nueva, repite = f.get("antigua") or "", f.get("nueva") or "", f.get("repite") or ""
    dni = valor("SELECT dni FROM iw_crm_personal WHERE operador_id=:i", i=op["id"]) or ""
    if not seguridad.autenticar(op["usuario"], antigua):
        return _ir("/erp/mi-clave", error="La contraseña actual no es correcta")
    if len(nueva) < 6:
        return _ir("/erp/mi-clave", error="La nueva contraseña debe tener al menos 6 caracteres")
    if nueva != repite:
        return _ir("/erp/mi-clave", error="Las contraseñas no coinciden")
    if nueva == antigua or (dni and nueva == dni):
        return _ir("/erp/mi-clave", error="Usa una contraseña distinta a tu DNI y a la anterior")
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_operador_clave (login_id, hash) VALUES (:i, :h)"), {"i": op["id"], "h": _hash(nueva)})
        c.execute(text("UPDATE iw_erp_acceso SET cambiar_clave=0 WHERE login_id=:i"), {"i": op["id"]})
    olvidar(int(op["id"]))
    e = estado(int(op["id"])) or {}
    return _ir(e.get("inicio") or "/", ok="Contraseña actualizada")


# ---------------------------------------------------------------- Ajustes › Gestión personal (Editar Operador)
SECCION_ERP = "ERP"


def de_operador(lid: int) -> dict:
    """DNI, acceso (todo / erp) y ficha de Personal enlazada, para el formulario del operador."""
    tablas()
    a = fila("SELECT dni, solo_erp, perfil FROM iw_erp_acceso WHERE login_id=:i", i=lid) if lid else None
    p = fila("SELECT id, nombre, dni, rol FROM iw_crm_personal WHERE operador_id=:i AND interno=0", i=lid) if lid else None
    return {"dni": (a or {}).get("dni") or (p or {}).get("dni") or "", "solo_erp": bool(a and a["solo_erp"]), "personal": p,
            "perfil": (a or {}).get("perfil") or (p or {}).get("rol") or ""}


def limpiar_fuera_de_erp(acceso_php: str) -> str:
    """Usuario solo ERP: se apagan los permisos de las demás secciones (igual no podría usarlos)."""
    from . import phpser
    d = phpser.loads(acceso_php or "") or {}
    if not isinstance(d, dict):
        return acceso_php
    for titulo, cols in permisos.SECCIONES:
        if titulo == SECCION_ERP:
            continue
        for _, items in cols:
            for ruta, _ in items:
                cur = d
                for k in ruta[:-1]:
                    cur = cur.get(k) if isinstance(cur, dict) else None
                    if cur is None:
                        break
                if isinstance(cur, dict) and ruta[-1] in cur:
                    cur[ruta[-1]] = ""
    return phpser.dumps(d)


def guardar_operador(lid: int, dni: str, solo_erp: bool, por: int, perfil: str = ""):
    """Guarda DNI y tipo de acceso del operador y lo enlaza con la ficha de Personal de ese DNI."""
    tablas()
    dni = "".join(ch for ch in (dni or "") if ch.isalnum())[:20]
    if dni and valor("SELECT COUNT(*) FROM iw_erp_acceso WHERE dni=:d AND login_id<>:i", d=dni, i=lid):
        raise ValueError(f"El DNI {dni} ya está puesto en otro operador")
    pers = fila("SELECT id, nombre, operador_id FROM iw_crm_personal WHERE dni=:d AND interno=0", d=dni) if dni else None
    if pers and pers["operador_id"] and int(pers["operador_id"]) != lid and valor("SELECT COUNT(*) FROM login WHERE id=:i", i=pers["operador_id"]):
        raise ValueError(f"{pers['nombre']} (DNI {dni}) ya está enlazado a otro operador")
    with engine.begin() as c:
        if dni:  # enlaza con su ficha de Personal (y suelta la que tenía antes, si era otra)
            c.execute(text("UPDATE iw_crm_personal SET operador_id=NULL WHERE operador_id=:i AND dni<>:d"), {"i": lid, "d": dni})
            if pers:
                c.execute(text("UPDATE iw_crm_personal SET operador_id=:i WHERE id=:p"), {"i": lid, "p": pers["id"]})
        existe = c.execute(text("SELECT COUNT(*) FROM iw_erp_acceso WHERE login_id=:i"), {"i": lid}).scalar()
        if existe:
            c.execute(text("UPDATE iw_erp_acceso SET dni=:d, solo_erp=:s, perfil=:r, personal_id=COALESCE(:p, personal_id) WHERE login_id=:i"),
                      {"d": dni, "s": 1 if solo_erp else 0, "r": perfil, "p": pers["id"] if pers else None, "i": lid})
        elif dni or solo_erp:
            c.execute(text("INSERT INTO iw_erp_acceso (login_id, personal_id, dni, perfil, solo_erp, cambiar_clave, creado_por) "
                           "VALUES (:i, :p, :d, :r, :s, 0, :o)"),
                      {"i": lid, "p": pers["id"] if pers else None, "d": dni, "r": perfil, "s": 1 if solo_erp else 0, "o": por})
    olvidar(lid)
    return pers


# ---------------------------------------------------------------- «Ver como» (solo el administrador principal, para probar)
# Como en cPanel: desde la barra de arriba el administrador elige un usuario y navega con su menú y permisos.
# Lo que haga mientras tanto queda registrado como «usuario-admin» (seguridad.VIA_ADMIN).
VERCOMO = "iw_vercomo"


def viendo_como(request) -> dict | None:
    """Si el administrador (id 1) está navegando como otra persona: su sesión original; si no, None."""
    from . import seguridad
    orig = seguridad.leer_cookie(request.cookies.get(VERCOMO))
    return orig if orig and int(orig.get("id") or 0) == 1 else None


def _es_admin(request) -> bool:
    op = request.state.op or {}
    return int(op.get("id") or 0) == 1 or bool(viendo_como(request))


def _tipo_usuario(l) -> str:
    if l.get("perfil"):
        return dict(TIPOS_ERP).get(l["perfil"]) or l["perfil"]
    return {0: "Administrador", 1: "Pagos", 2: "Soporte técnico", 3: "Vendedor"}.get(int(l.get("privilege") or 0), "Operador")


@r.get("/admin/ver-como/lista")
def ver_como_lista(request: Request):
    if not _es_admin(request):
        return JSONResponse([], status_code=403)
    actual = int((request.state.op or {}).get("id") or 0)
    out = []
    for l in filas("SELECT l.id, l.username, l.nombre, l.privilege, a.perfil, a.solo_erp FROM login l "
                   "LEFT JOIN iw_erp_acceso a ON a.login_id=l.id WHERE l.id<>1 AND l.estado=1 ORDER BY l.nombre, l.username"):
        out.append({"id": l["id"], "usuario": l["username"], "nombre": l["nombre"] or l["username"],
                    "tipo": ("Solo ERP · " if l["solo_erp"] else "") + (_tipo_usuario(dict(l)) or ""), "actual": l["id"] == actual})
    return JSONResponse(out)


def _entrar(request: Request, lid: int, error_a: str):
    from . import seguridad
    if not _es_admin(request):
        return RedirectResponse(error_a + "?error=" + quote("Solo el administrador principal puede ver como otra persona"), status_code=303)
    l = fila("SELECT id, username, nombre, privilege FROM login WHERE id=:i AND id<>1 AND estado=1", i=lid)
    if not l:
        return RedirectResponse(error_a + "?error=" + quote("Ese usuario no existe o está deshabilitado"), status_code=303)
    olvidar(int(l["id"]))
    rol = valor("SELECT COALESCE(NULLIF(a.perfil, ''), p.rol) FROM login l LEFT JOIN iw_erp_acceso a ON a.login_id=l.id "
                "LEFT JOIN iw_crm_personal p ON p.operador_id=l.id WHERE l.id=:i LIMIT 1", i=l["id"]) or ""
    e = estado(int(l["id"])) or {}
    inicio = INICIO.get(rol) or (e.get("inicio") if e.get("solo_erp") else "/")
    from . import acceso as _ac
    if inicio != "/" and not _ac.puede({"id": int(l["id"])}, "GET", inicio):
        inicio = "/"  # su perfil del ERP apunta a una sección que no tiene en sus permisos: se abre el Inicio
    resp = RedirectResponse(inicio, status_code=303)
    if not viendo_como(request):  # se guarda la sesión original solo la primera vez (se puede saltar de un usuario a otro)
        resp.set_cookie(VERCOMO, request.cookies.get(seguridad.COOKIE), httponly=True, samesite="lax")
    resp.set_cookie(seguridad.COOKIE, seguridad.crear_cookie({"id": l["id"], "usuario": l["username"], "nombre": l["nombre"] or l["username"],
                                                              "nivel": int(l["privilege"] or 0)}), httponly=True, samesite="lax")
    tok = seguridad.VIA_ADMIN.set("")
    crud.log(0, 1, f"Administrador entra como {l['username']} para probar (Ver como)")
    seguridad.VIA_ADMIN.reset(tok)
    return resp


@r.get("/admin/ver-como/{lid:int}")
def ver_como_usuario(request: Request, lid: int):
    return _entrar(request, lid, "/")


@r.get("/erp/personal/{pid:int}/ver-como")
def ver_como(request: Request, pid: int):
    lid = valor("SELECT operador_id FROM iw_crm_personal WHERE id=:i", i=pid) or 0
    if not lid:
        return RedirectResponse("/erp/personal/accesos?error=" + quote("Esa persona no tiene usuario del sistema"), status_code=303)
    return _entrar(request, int(lid), "/erp/personal/accesos")


@r.get("/erp/ver-como/salir")
def ver_como_salir(request: Request):
    from . import seguridad
    if not viendo_como(request):
        return RedirectResponse("/", status_code=303)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(seguridad.COOKIE, request.cookies.get(VERCOMO), httponly=True, samesite="lax")
    resp.delete_cookie(VERCOMO)
    return resp
