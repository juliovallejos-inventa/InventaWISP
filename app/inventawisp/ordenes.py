"""ERP › Órdenes de trabajo: el coordinador crea los trabajos y los técnicos los atienden.

- Tipos: avería, mantenimiento, instalación, trabajo de planta externa, trabajo de planta interna, otro.
- Avería, mantenimiento, instalación y otro: el coordinador los asigna directo a un técnico.
- Planta externa / interna: el coordinador NO asigna; la orden va a la bandeja del jefe de planta, que la asigna a uno
  de sus técnicos (según su función).
- El técnico la ve en su agenda (ERP › Técnico), la inicia y la cierra con una nota. Las cerradas cuentan en sus metas
  (ERP › Jefatura de planta).
- Los trabajos de planta viven también en Tareas (MikroWISP), departamento «Planta externa» / «Planta interna»: cada orden
  de planta crea su tarea (operador = técnico) y lo que se haga en Tareas (asignar operador, pasar a EN CURSO o CERRADO,
  o crear allí una tarea de esos departamentos) vuelve a la orden. Así no se registra dos veces (Julio, 07/12).
Permisos: crm/campo/ordenes (coordinación: crear, asignar), crm/campo/planta (jefe de planta: su bandeja),
crm/campo/tecnico (el técnico: iniciar y cerrar las suyas), crm/campo/admin (todo).
"""
import re
import time
from datetime import datetime

from fastapi import APIRouter, Request
from sqlalchemy import text

from . import ventas_campo as vc
from .db import engine, fila, filas, valor

r = APIRouter()
BASE = "/erp/ordenes"
TIPOS = {"averia": "Avería", "mantenimiento": "Mantenimiento", "instalacion": "Instalación", "planta_externa": "Trabajo de planta externa",
         "planta_interna": "Trabajo de planta interna", "otro": "Otro trabajo"}
DE_PLANTA = ("planta_externa", "planta_interna")
ESTADOS = {"pendiente": ("Por asignar", "#f59c1a"), "asignada": ("Asignada", "#348fe2"), "en_curso": ("En curso", "#727cb6"),
           "cerrada": ("Cerrada", "#00acac"), "anulada": ("Anulada", "#8a96a3")}
PRIORIDADES = {"normal": "Normal", "alta": "Alta", "urgente": "Urgente"}
# a qué meta del técnico suma cada tipo (ERP › Jefatura de planta)
ACTIVIDAD = {"averia": "averias", "instalacion": "instalaciones", "mantenimiento": "otras", "planta_externa": "otras",
             "planta_interna": "otras", "otro": "otras"}


def tablas():
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_erp_ordenes (id INT AUTO_INCREMENT PRIMARY KEY, tipo VARCHAR(20) NOT NULL, "
            "cliente_id INT NOT NULL DEFAULT 0, nombre VARCHAR(180) NOT NULL DEFAULT '', direccion VARCHAR(250) NOT NULL DEFAULT '', "
            "telefono VARCHAR(60) NOT NULL DEFAULT '', detalle TEXT, prioridad VARCHAR(10) NOT NULL DEFAULT 'normal', "
            "jefe_planta_id INT NULL, tecnico_id INT NULL, estado VARCHAR(12) NOT NULL DEFAULT 'pendiente', fecha_prog DATETIME NULL, "
            "creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, asignado DATETIME NULL, asignado_por INT NULL, "
            "iniciado DATETIME NULL, cerrado DATETIME NULL, cerrado_por INT NULL, nota_cierre TEXT, "
            "KEY k_tec (tecnico_id, estado), KEY k_est (estado)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS tarea_id BIGINT NULL"))
        c.execute(text("ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS coordenadas VARCHAR(60) NOT NULL DEFAULT ''"))


def gps_txt(s) -> str:
    """«lat,lng» normalizado desde lo que pegue la persona (coordenadas o enlace de Google Maps); '' si no hay."""
    s = str(s or "").strip()
    if not s:
        return ""
    m = re.search(r"(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)", s)
    if not m:
        raise ValueError("Coordenadas no válidas: pon «latitud,longitud» o pega el enlace de Google Maps")
    la, lo = float(m.group(1)), float(m.group(2))
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        raise ValueError("Coordenadas fuera de rango")
    return f"{la:.7f},{lo:.7f}"


def _gps_cliente(cid: int) -> str:
    if not cid:
        return ""
    g = valor("SELECT coordenadas FROM tblservicios WHERE idcliente=:c AND coordenadas LIKE '%,%' ORDER BY id DESC LIMIT 1", c=int(cid))
    try:
        return gps_txt(g)
    except ValueError:
        return ""


# ---------------------------------------------------------------- enlace con Tareas (MikroWISP)
DEPTOS = {"planta_externa": "Planta externa", "planta_interna": "Planta interna"}
T_ESTADO = {"pendiente": 0, "asignada": 0, "en_curso": 2, "cerrada": 1, "anulada": 1}
_ULT = 0.0


def _depto(tipo: str) -> int:
    """Id del departamento de Tareas para ese tipo de planta (se crea la primera vez, sin mostrarse en el portal)."""
    nombre = DEPTOS[tipo]
    d = valor("SELECT id FROM departamentos WHERE dp=:n ORDER BY id LIMIT 1", n=nombre)
    if d:
        return int(d)
    with engine.begin() as c:
        return int(c.execute(text("INSERT INTO departamentos (dp, dsp, maildp, color, portal, asuntos) VALUES (:n, '.', '', '#727cb6', '', '')"),
                             {"n": nombre}).lastrowid)


def _a_tarea(oid: int):
    """Crea o actualiza la tarea de una orden de planta."""
    from . import phpser
    o = fila("SELECT o.*, p.operador_id FROM iw_erp_ordenes o LEFT JOIN iw_crm_personal p ON p.id=o.tecnico_id WHERE o.id=:i", i=oid)
    if not o or o["tipo"] not in DE_PLANTA:
        return
    desc = (o["detalle"] or "") + (f"\n\nCierre: {o['nota_cierre']}" if o.get("nota_cierre") else "")
    d = {"titulo": f"{TIPOS[o['tipo']]}: {o['nombre'] or o['direccion'] or ''}"[:250] + f" (orden ERP Nº {oid})", "estado": T_ESTADO.get(o["estado"], 0),
         "fecha_inicio": o["fecha_prog"] or o["creado"] or datetime.now(), "cliente": int(o["cliente_id"] or 0),
         "operador": int(o["operador_id"] or 0), "direccion": o["direccion"] or "", "descripcion": desc,
         "departamento": _depto(o["tipo"]), "fecha_fin": o["cerrado"] if o["estado"] in ("cerrada", "anulada") else None}
    if o["coordenadas"]:
        d["gps"] = o["coordenadas"]
    tid = o.get("tarea_id")
    with engine.begin() as c:
        if tid and c.execute(text("SELECT COUNT(*) FROM tareas WHERE id=:i"), {"i": tid}).scalar():
            c.execute(text("UPDATE tareas SET " + ", ".join(f"{k}=:{k}" for k in d) + " WHERE id=:i"), {**d, "i": tid})
        else:
            d.setdefault("gps", "")
            d.update(horas=1, minutos=0, tareas=phpser.dumps({}), idproyecto=1)
            tid = c.execute(text(f"INSERT INTO tareas ({', '.join(d)}) VALUES ({', '.join(':' + k for k in d)})"), d).lastrowid
            c.execute(text("UPDATE iw_erp_ordenes SET tarea_id=:t WHERE id=:i"), {"t": tid, "i": oid})


def _gps_ok(g) -> str:
    try:
        return gps_txt(g)
    except ValueError:
        return ""


def sincronizar_tareas(forzar: bool = False):
    """Lo hecho en Tareas (departamentos de planta) vuelve a las órdenes: tareas nuevas, operador, en curso, cerrado o eliminada."""
    global _ULT
    if not forzar and time.time() - _ULT < 15:
        return
    _ULT = time.time()
    tablas()
    deps = {int(x["id"]): t for t, n in DEPTOS.items() for x in filas("SELECT id FROM departamentos WHERE dp=:n", n=n)}
    if not deps:
        return
    gente = filas("SELECT id, operador_id, jefe_id FROM iw_crm_personal WHERE operador_id IS NOT NULL AND interno=0")
    por_login = {int(x["operador_id"]): int(x["id"]) for x in gente}
    jefe_de = {int(x["id"]): x["jefe_id"] for x in gente}
    jefes = [int(x["id"]) for x in filas("SELECT id FROM iw_crm_personal WHERE rol='jefe_planta' AND activo=1 AND interno=0")]
    lista_dep = ",".join(str(k) for k in deps)
    with engine.begin() as c:
        # 1. tareas de planta creadas directo en Tareas → orden
        for t in c.execute(text(f"SELECT t.*, u.nombre ncli FROM tareas t LEFT JOIN usuarios u ON u.id=t.cliente WHERE t.departamento IN ({lista_dep}) "
                                "AND t.id NOT IN (SELECT tarea_id FROM iw_erp_ordenes WHERE tarea_id IS NOT NULL)")).mappings().all():
            tec = por_login.get(int(t["operador"] or 0))
            est = {1: "cerrada", 2: "en_curso"}.get(int(t["estado"] or 0)) or ("asignada" if tec else "pendiente")
            c.execute(text("INSERT INTO iw_erp_ordenes (tipo, cliente_id, nombre, direccion, detalle, jefe_planta_id, tecnico_id, estado, fecha_prog, "
                           "creado, asignado, iniciado, cerrado, nota_cierre, tarea_id, coordenadas) VALUES (:tipo, :cli, :nom, :dir, :det, :jefe, :tec, :est, :fp, "
                           "NOW(), :asig, :ini, :cer, :nota, :tid, :gps)"),
                      {"tipo": deps[int(t["departamento"])], "cli": int(t["cliente"] or 0), "nom": (t["ncli"] or t["titulo"] or "")[:180],
                       "dir": (t["direccion"] or "")[:250], "det": ((t["titulo"] or "") + "\n" + (t["descripcion"] or "")).strip()[:3000],
                       "jefe": (jefe_de.get(tec) if jefe_de.get(tec) in jefes else None) or (jefes[0] if len(jefes) == 1 else None),
                       "tec": tec, "est": est, "fp": t["fecha_inicio"],
                       "asig": datetime.now() if tec else None, "ini": datetime.now() if est in ("en_curso", "cerrada") else None,
                       "cer": (t["fecha_fin"] or datetime.now()) if est == "cerrada" else None,
                       "nota": "Cerrada en Tareas" if est == "cerrada" else None, "tid": int(t["id"]),
                       "gps": _gps_ok(t["gps"]) or _gps_cliente(int(t["cliente"] or 0))})
        # 2. órdenes abiertas con tarea: operador, en curso, cerrado o tarea eliminada
        for o in c.execute(text("SELECT o.id, o.estado, o.tecnico_id, o.coordenadas, t.id tid, t.estado test, t.operador, t.fecha_fin, t.gps "
                                "FROM iw_erp_ordenes o "
                                "LEFT JOIN tareas t ON t.id=o.tarea_id WHERE o.tarea_id IS NOT NULL "
                                "AND o.estado IN ('pendiente','asignada','en_curso')")).mappings().all():
            if o["tid"] is None:
                c.execute(text("UPDATE iw_erp_ordenes SET estado='anulada', cerrado=NOW(), nota_cierre='Tarea eliminada en Tareas' WHERE id=:i"), {"i": o["id"]})
                continue
            sets = {}
            g = _gps_ok(o["gps"])
            if g and g != o["coordenadas"]:
                sets["coordenadas"] = g
            tec = por_login.get(int(o["operador"] or 0))
            if tec and tec != int(o["tecnico_id"] or 0):
                sets.update(tecnico_id=tec, asignado=datetime.now())
                if o["estado"] == "pendiente":
                    sets["estado"] = "asignada"
            if int(o["test"] or 0) == 1:
                sets.update(estado="cerrada", cerrado=o["fecha_fin"] or datetime.now(), nota_cierre="Cerrada en Tareas")
            elif int(o["test"] or 0) == 2 and o["estado"] != "en_curso":
                sets.update(estado="en_curso", iniciado=datetime.now())
            if sets:
                c.execute(text("UPDATE iw_erp_ordenes SET " + ", ".join(f"{k}=:{k}" for k in sets) + " WHERE id=:i"), {**sets, "i": o["id"]})


def _quien(request):
    """(es_coordinacion, ficha del jefe de planta o None, ficha propia)."""
    from . import acceso
    me = vc.yo(request)
    coord = acceso.es_libre(request.state.op) or vc._puede(request, "admin") or vc._puede(request, "ordenes")
    jefe = me if me and me["rol"] == "jefe_planta" and vc._puede(request, "planta") else None
    return coord, jefe, me


def _tecnicos(jefe_id: int | None = None):
    """Técnicos activos con su función; si jefe_id, solo los suyos."""
    from . import planta
    planta.tablas()
    cond = " AND p.jefe_id=:j" if jefe_id else ""
    gente = filas("SELECT p.id, p.nombre, p.operador_id FROM iw_crm_personal p WHERE p.interno=0 AND p.activo=1 "
                  f"AND p.rol IN ('tecnico','lider_cuadrilla'){cond} ORDER BY p.nombre", **({"j": jefe_id} if jefe_id else {}))
    fx = {}
    for x in filas("SELECT personal_id, funcion FROM iw_erp_tecnico_funciones"):
        fx.setdefault(int(x["personal_id"]), []).append(planta.FUNCIONES.get(x["funcion"], x["funcion"]).replace("Técnico ", ""))
    return [{**dict(g), "funciones": ", ".join(fx.get(int(g["id"]), []))} for g in gente]


def _decorar(o):
    o = dict(o)
    o["tipo_txt"] = TIPOS.get(o["tipo"], o["tipo"])
    o["estado_txt"], o["estado_color"] = ESTADOS.get(o["estado"], (o["estado"], "#8a96a3"))
    o["de_planta"] = o["tipo"] in DE_PLANTA
    return o


SELECT = ("SELECT o.*, t.nombre ntecnico, j.nombre njefe, l.username ncreador FROM iw_erp_ordenes o "
          "LEFT JOIN iw_crm_personal t ON t.id=o.tecnico_id LEFT JOIN iw_crm_personal j ON j.id=o.jefe_planta_id "
          "LEFT JOIN login l ON l.id=o.creado_por ")


BANDEJA = "/erp/planta/bandeja"


def _base(request) -> str:
    """A dónde vuelve: coordinación a Órdenes de trabajo; el jefe de planta a su bandeja (cada pestaña con su propio permiso)."""
    coord, _jefe, _me = _quien(request)
    return BASE if coord else BANDEJA


@r.get(BANDEJA)
def bandeja_planta(request: Request):
    return lista(request, solo_planta=True)


@r.get(BASE)
def lista(request: Request, solo_planta: bool = False):
    tablas()
    sincronizar_tareas()
    coord, jefe, _me = _quien(request)
    if not coord and not jefe:
        return vc._ir("/erp/tecnico", error="Órdenes de trabajo es para coordinación y jefes de planta")
    q = request.query_params
    ver = q.get("ver") if q.get("ver") in ("abiertas", "cerradas", "todas") else "abiertas"
    cond = ["1=1"]
    if jefe and not coord:  # bandeja del jefe de planta: lo de planta que le llega y lo de sus técnicos
        cond.append(f"(o.tipo IN ('planta_externa','planta_interna') AND (o.jefe_planta_id IS NULL OR o.jefe_planta_id={int(jefe['id'])}) "
                    f"OR o.tecnico_id IN (SELECT id FROM iw_crm_personal WHERE jefe_id={int(jefe['id'])}))")
    if ver == "abiertas":
        cond.append("o.estado IN ('pendiente','asignada','en_curso')")
    elif ver == "cerradas":
        cond.append("o.estado IN ('cerrada','anulada')")
    tipo = q.get("tipo", "")
    p = {}
    bandeja = solo_planta or q.get("bandeja") == "planta"
    if bandeja:
        cond.append("o.tipo IN ('planta_externa','planta_interna')")
    if tipo in TIPOS:
        cond.append("o.tipo=:t"); p["t"] = tipo
    ordenes = [_decorar(x) for x in filas(SELECT + "WHERE " + " AND ".join(cond) + " ORDER BY o.estado='pendiente' DESC, "
                                          "FIELD(o.prioridad,'urgente','alta','normal'), o.fecha_prog IS NULL, o.fecha_prog, o.id DESC LIMIT 500", **p)]
    jefes = filas("SELECT id, nombre FROM iw_crm_personal WHERE rol='jefe_planta' AND activo=1 AND interno=0 ORDER BY nombre")
    from . import fotos
    fts = fotos.de("orden", [o["id"] for o in ordenes])
    for o in ordenes:
        o["fotos"] = fts.get(int(o["id"]), [])
    return vc._pagina(request, "erp_ordenes.html", f_cats=fotos.CATEGORIAS, volver_url=str(request.url.path) + ("?" + request.url.query if request.url.query else ""), titulo="Órdenes de trabajo" if coord else "Bandeja de planta", ordenes=ordenes,
                      ver=ver, tipo=tipo, tipos=TIPOS, bandeja=bandeja, de_planta=DE_PLANTA, prioridades=PRIORIDADES, coord=coord, jefe=jefe,
                      jefes=jefes, tec_todos=_tecnicos() if coord else [], tec_jefe=_tecnicos(int(jefe["id"])) if jefe else [])


def _fecha(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        raise ValueError("Fecha no válida") from None


@r.post(BASE + "/nueva")
async def nueva(request: Request):
    tablas()
    coord, _jefe, _me = _quien(request)
    form = await request.form()
    g = lambda k: " ".join(str(form.get(k) or "").split())  # noqa: E731
    try:
        if not coord:
            raise ValueError("Solo coordinación crea órdenes de trabajo")
        tipo = g("tipo")
        if tipo not in TIPOS:
            raise ValueError("Elige el tipo de trabajo")
        d = {"tipo": tipo, "prioridad": g("prioridad") if g("prioridad") in PRIORIDADES else "normal", "detalle": (form.get("detalle") or "").strip()[:3000],
             "nombre": g("nombre")[:180], "direccion": g("direccion")[:250], "telefono": g("telefono")[:60], "cliente_id": 0,
             "fecha_prog": _fecha(form.get("fecha_prog")), "creado_por": vc._op(request), "estado": "pendiente",
             "coordenadas": gps_txt(form.get("coordenadas"))}
        cli = g("cliente")
        if cli:
            u = fila("SELECT id, nombre, direccion_principal, movil, telefono FROM usuarios WHERE id=:i OR cedula=:c ORDER BY id=:i DESC LIMIT 1",
                     i=int(cli) if cli.isdigit() else 0, c=cli)
            if not u:
                raise ValueError(f"No encuentro al cliente «{cli}» (Nº o DNI)")
            d["cliente_id"] = int(u["id"])
            d["nombre"] = d["nombre"] or (u["nombre"] or "")[:180]
            d["direccion"] = d["direccion"] or (u["direccion_principal"] or "")[:250]
            d["telefono"] = d["telefono"] or (u["movil"] or u["telefono"] or "")[:60]
            d["coordenadas"] = d["coordenadas"] or _gps_cliente(int(u["id"]))
        if not d["nombre"] and not d["direccion"]:
            raise ValueError("Pon el cliente (Nº o DNI) o al menos el nombre y la dirección del trabajo")
        if not d["detalle"]:
            raise ValueError("Describe el trabajo a realizar")
        if tipo in DE_PLANTA:  # va a la bandeja del jefe de planta (el elegido o, si hay uno solo, ese)
            j = g("jefe_planta_id")
            jefes = [int(x["id"]) for x in filas("SELECT id FROM iw_crm_personal WHERE rol='jefe_planta' AND activo=1 AND interno=0")]
            d["jefe_planta_id"] = int(j) if j.isdigit() and int(j) in jefes else (jefes[0] if len(jefes) == 1 else None)
        else:
            t = g("tecnico_id")
            if t.isdigit():
                d.update(tecnico_id=int(t), estado="asignada", asignado=datetime.now(), asignado_por=vc._op(request))
        with engine.begin() as c:
            oid = c.execute(text(f"INSERT INTO iw_erp_ordenes ({', '.join(d)}) VALUES ({', '.join(':' + k for k in d)})"), d).lastrowid
        if tipo in DE_PLANTA:
            _a_tarea(oid)
        from . import crud
        crud.log(d["cliente_id"], vc._op(request), f"Orden de trabajo Nº {oid} creada: {TIPOS[tipo]}"
                 + (" (a la bandeja de planta)" if tipo in DE_PLANTA else ""))
    except ValueError as e:
        return vc._ir(BASE, error=str(e))
    return vc._ir(BASE, ok=f"Orden Nº {oid} creada" + (": está en la bandeja del jefe de planta" if tipo in DE_PLANTA
                                                         else ": asignada" if d.get("tecnico_id") else ": falta asignar técnico"))


@r.post(BASE + "/{oid:int}/asignar")
async def asignar(request: Request, oid: int):
    tablas()
    coord, jefe, _me = _quien(request)
    form = await request.form()
    try:
        o = fila("SELECT * FROM iw_erp_ordenes WHERE id=:i", i=oid)
        if not o or o["estado"] not in ("pendiente", "asignada"):
            raise ValueError("La orden no existe o ya está en curso / cerrada")
        t = str(form.get("tecnico_id") or "")
        if not t.isdigit():
            raise ValueError("Elige el técnico")
        tid = int(t)
        if o["tipo"] in DE_PLANTA:
            # la asigna el jefe de planta a sus técnicos (el administrador también puede)
            from . import acceso
            admin = acceso.es_libre(request.state.op) or vc._puede(request, "admin")
            if not admin and not (jefe and (o["jefe_planta_id"] in (None, int(jefe["id"])))):
                raise ValueError("Los trabajos de planta los asigna el jefe de planta")
            if jefe and not admin and tid not in {int(x["id"]) for x in _tecnicos(int(jefe["id"]))}:
                raise ValueError("Ese técnico no está a tu cargo")
        elif not coord:
            raise ValueError("Esta orden la asigna coordinación")
        if tid not in {int(x["id"]) for x in _tecnicos()}:
            raise ValueError("Ese técnico no existe o está inactivo")
        sets = {"tecnico_id": tid, "estado": "asignada", "asignado": datetime.now(), "asignado_por": vc._op(request),
                "fecha_prog": _fecha(form.get("fecha_prog")) or o["fecha_prog"]}
        if o["tipo"] in DE_PLANTA and jefe and not o["jefe_planta_id"]:
            sets["jefe_planta_id"] = int(jefe["id"])
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ordenes SET " + ", ".join(f"{k}=:{k}" for k in sets) + " WHERE id=:i"), {**sets, "i": oid})
        _a_tarea(oid)
        nt = valor("SELECT nombre FROM iw_crm_personal WHERE id=:i", i=tid)
        from . import crud
        crud.log(o["cliente_id"], vc._op(request), f"Orden de trabajo Nº {oid} asignada a {nt}")
    except ValueError as e:
        return vc._ir(_base(request), error=str(e))
    return vc._ir(_base(request), ok=f"Orden Nº {oid} asignada a {nt}")


@r.post(BASE + "/{oid:int}/anular")
async def anular(request: Request, oid: int):
    tablas()
    coord, _jefe, _me = _quien(request)
    form = await request.form()
    if not coord:
        return vc._ir(BASE, error="Solo coordinación anula órdenes")
    motivo = " ".join(str(form.get("motivo") or "").split())[:500]
    with engine.begin() as c:
        n = c.execute(text("UPDATE iw_erp_ordenes SET estado='anulada', cerrado=NOW(), cerrado_por=:o, nota_cierre=:m "
                           "WHERE id=:i AND estado IN ('pendiente','asignada','en_curso')"), {"o": vc._op(request), "m": motivo, "i": oid}).rowcount
    if n:
        _a_tarea(oid)
    return vc._ir(BASE, ok=f"Orden Nº {oid} anulada") if n else vc._ir(BASE, error="La orden ya estaba cerrada")


# ---------------------------------------------------------------- lado del técnico
def del_tecnico(lid: int) -> list[dict]:
    """Órdenes abiertas del técnico (por su usuario) para su agenda."""
    tablas()
    sincronizar_tareas()
    pid = valor("SELECT id FROM iw_crm_personal WHERE operador_id=:o AND interno=0 LIMIT 1", o=lid)
    if not pid:
        return []
    return [_decorar(x) for x in filas(SELECT + "WHERE o.tecnico_id=:p AND o.estado IN ('asignada','en_curso') "
                                        "ORDER BY o.estado='en_curso' DESC, FIELD(o.prioridad,'urgente','alta','normal'), o.fecha_prog IS NULL, o.fecha_prog",
                                        p=int(pid))]


def _mia(request, oid):
    o = fila("SELECT * FROM iw_erp_ordenes WHERE id=:i", i=oid)
    if not o:
        raise ValueError("La orden no existe")
    pid = valor("SELECT id FROM iw_crm_personal WHERE operador_id=:o AND interno=0 LIMIT 1", o=vc._op(request))
    coord, _j, _m = _quien(request)
    if not coord and (not pid or int(o["tecnico_id"] or 0) != int(pid)):
        raise ValueError("Esta orden no está asignada a ti")
    return o


@r.post(BASE + "/{oid:int}/iniciar")
def iniciar(request: Request, oid: int):
    tablas()
    try:
        _mia(request, oid)
        with engine.begin() as c:
            n = c.execute(text("UPDATE iw_erp_ordenes SET estado='en_curso', iniciado=NOW() WHERE id=:i AND estado='asignada'"), {"i": oid}).rowcount
        if not n:
            raise ValueError("La orden no está asignada (o ya se inició)")
        _a_tarea(oid)
    except ValueError as e:
        return vc._ir("/erp/tecnico", error=str(e))
    return vc._ir("/erp/tecnico", ok=f"Orden Nº {oid} en curso")


@r.post(BASE + "/{oid:int}/ubicacion")
async def ubicacion(request: Request, oid: int):
    """El técnico (o coordinación) guarda dónde está el trabajo: GPS del celular o coordenadas pegadas."""
    tablas()
    form = await request.form()
    volver = "/erp/tecnico" if str(form.get("volver") or "") != "ordenes" else _base(request)
    try:
        if not _quien(request)[1]:  # el jefe de planta también puede marcarla
            _mia(request, oid)
        g = gps_txt(form.get("coordenadas"))
        if not g:
            raise ValueError("Toma la ubicación con el GPS o pega las coordenadas")
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ordenes SET coordenadas=:g WHERE id=:i"), {"g": g, "i": oid})
        _a_tarea(oid)
    except ValueError as e:
        return vc._ir(volver, error=str(e))
    return vc._ir(volver, ok=f"Ubicación de la orden Nº {oid} guardada")


@r.post(BASE + "/{oid:int}/cerrar")
async def cerrar(request: Request, oid: int):
    tablas()
    form = await request.form()
    try:
        o = _mia(request, oid)
        nota = (form.get("nota") or "").strip()[:3000]
        if not nota:
            raise ValueError("Escribe qué se hizo para cerrar la orden")
        with engine.begin() as c:
            n = c.execute(text("UPDATE iw_erp_ordenes SET estado='cerrada', cerrado=NOW(), cerrado_por=:u, nota_cierre=:n, "
                               "iniciado=COALESCE(iniciado, NOW()) WHERE id=:i AND estado IN ('asignada','en_curso')"),
                          {"u": vc._op(request), "n": nota, "i": oid}).rowcount
        if not n:
            raise ValueError("La orden ya estaba cerrada")
        _a_tarea(oid)
        from . import crud
        crud.log(o["cliente_id"], vc._op(request), f"Orden de trabajo Nº {oid} cerrada ({TIPOS.get(o['tipo'], o['tipo'])}): {nota[:200]}")
    except ValueError as e:
        return vc._ir("/erp/tecnico", error=str(e))
    return vc._ir("/erp/tecnico", ok=f"Orden Nº {oid} cerrada")


def hechas_por_tecnico(desde, hasta) -> dict[int, dict]:
    """Por técnico (ficha): órdenes cerradas en el periodo, sumadas a la actividad de su meta."""
    tablas()
    sincronizar_tareas()
    out: dict[int, dict] = {}
    for x in filas("SELECT tecnico_id p, tipo, COUNT(*) n FROM iw_erp_ordenes WHERE estado='cerrada' AND tecnico_id IS NOT NULL "
                   "AND cerrado>=:d AND cerrado<:h GROUP BY tecnico_id, tipo", d=desde, h=hasta):
        a = ACTIVIDAD.get(x["tipo"], "otras")
        out.setdefault(int(x["p"]), {}).setdefault(a, 0)
        out[int(x["p"])][a] += int(x["n"])
    return out
