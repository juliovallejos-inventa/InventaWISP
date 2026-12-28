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
from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from sqlalchemy import text

from . import ventas_campo as vc
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/erp/ordenes"
TIPOS = {"averia": "Avería", "mantenimiento": "Mantenimiento", "instalacion": "Instalación", "planta_externa": "Trabajo de planta externa",
         "planta_interna": "Trabajo de planta interna", "cambio_equipo": "Cambio de equipo / ONU", "recojo": "Recojo de equipos", "otro": "Otro trabajo"}
DE_PLANTA = ("planta_externa", "planta_interna")
ESTADOS = {"pendiente": ("Por asignar", "#f59c1a"), "asignada": ("Asignada", "#348fe2"), "en_curso": ("En curso", "#727cb6"),
           "cerrada": ("Cerrada", "#00acac"), "anulada": ("Anulada", "#8a96a3")}
PRIORIDADES = {"normal": "Normal", "alta": "Alta", "urgente": "Urgente"}
# a qué meta del técnico suma cada tipo (ERP › Jefatura de planta)
ACTIVIDAD = {"averia": "averias", "instalacion": "instalaciones", "mantenimiento": "otras", "planta_externa": "otras",
             "planta_interna": "otras", "cambio_equipo": "averias", "recojo": "otras", "otro": "otras"}
# tipos que se piden desde un ticket de soporte (Julio 07/12)
TIPOS_TICKET = ("averia", "mantenimiento", "cambio_equipo", "otro")
MOTIVOS_CAMBIO = {"malograda": "Malograda / no enciende", "senal": "Sin señal / LOS", "mejora": "Mejora de equipo",
                  "cliente": "El cliente pidió el cambio", "otro": "Otro motivo"}


@una_vez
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
        c.execute(text("ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS ticket_id INT NULL"))
        c.execute(text("ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS onu_vieja VARCHAR(40) NOT NULL DEFAULT ''"))
        c.execute(text("ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS onu_nueva VARCHAR(40) NOT NULL DEFAULT ''"))
        c.execute(text("ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS reemplazado DATETIME NULL"))
        c.execute(text("ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS tipo_viejo VARCHAR(40) NOT NULL DEFAULT ''"))
        c.execute(text("ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS tipo_nuevo VARCHAR(40) NOT NULL DEFAULT ''"))
        # ubicación del cliente que toma el técnico y coordinación aplica a uno o varios servicios (Julio, 18/12)
        for col in ("servicio_id INT NULL", "ubic_nueva VARCHAR(60) NOT NULL DEFAULT ''", "ubic_anterior VARCHAR(60) NOT NULL DEFAULT ''",
                    "ubic_prec INT NULL", "ubic_motivo VARCHAR(60) NOT NULL DEFAULT ''", "ubic_nota VARCHAR(250) NOT NULL DEFAULT ''",
                    "ubic_por INT NULL", "ubic_fecha DATETIME NULL", "ubic_estado VARCHAR(12) NOT NULL DEFAULT ''",
                    "ubic_aplico INT NULL", "ubic_servicios VARCHAR(120) NOT NULL DEFAULT ''",
                    # cambio de equipo pedido desde una avería y aprobado por coordinación (Julio, 18/12)
                    "cambio_estado VARCHAR(12) NOT NULL DEFAULT ''", "cambio_motivo VARCHAR(20) NOT NULL DEFAULT ''",
                    "cambio_nota VARCHAR(500) NOT NULL DEFAULT ''", "cambio_pedido DATETIME NULL", "cambio_por INT NULL",
                    "cambio_resuelto DATETIME NULL", "cambio_resolvio INT NULL", "cambio_rechazo VARCHAR(300) NOT NULL DEFAULT ''",
                    "cambio_recordado DATETIME NULL",
                    # código de planta PEXT/PINT-DDMMAAAA-NNN y título que se escribió en Tareas (Julio, 18/12)
                    "codigo VARCHAR(30) NOT NULL DEFAULT ''", "titulo VARCHAR(250) NOT NULL DEFAULT ''"):
            c.execute(text(f"ALTER TABLE iw_erp_ordenes ADD COLUMN IF NOT EXISTS {col}"))


PREFIJO = {"planta_externa": "PEXT", "planta_interna": "PINT"}


def proximo_codigo(tipo: str, dia=None) -> str:
    """Siguiente código libre del día para ese tipo (sin reservarlo)."""
    base = f"{PREFIJO[tipo]}-{(dia or datetime.now()):%d%m%Y}-"
    usados = {x["codigo"] for x in filas("SELECT codigo FROM iw_erp_ordenes WHERE codigo LIKE :b", b=base + "%")}
    n = 1
    while f"{base}{n:03d}" in usados:
        n += 1
    return f"{base}{n:03d}"


def codigo_en(t: str) -> str:
    m = re.match(r"\s*(P(?:EXT|INT)-\d{8}-\d{3})", t or "")
    return m.group(1) if m else ""


def codificar() -> list[int]:
    """Da su código a las órdenes de planta que no lo tienen: PEXT o PINT-DDMMAAAA-NNN (Nº del trabajo del día, por tipo).
    Devuelve las órdenes codificadas (para poner el código en el título de su tarea)."""
    hechas = []
    with engine.begin() as c:
        for o in c.execute(text("SELECT id, tipo, creado FROM iw_erp_ordenes WHERE tipo IN ('planta_externa','planta_interna') AND codigo='' "
                                "ORDER BY creado, id")).mappings().all():
            base = f"{PREFIJO[o['tipo']]}-{(o['creado'] or datetime.now()):%d%m%Y}-"
            usados = {x[0] for x in c.execute(text("SELECT codigo FROM iw_erp_ordenes WHERE codigo LIKE :b"), {"b": base + "%"}).all()}
            n = 1
            while f"{base}{n:03d}" in usados:
                n += 1
            c.execute(text("UPDATE iw_erp_ordenes SET codigo=:c WHERE id=:i"), {"c": f"{base}{n:03d}", "i": o["id"]})
            hechas.append(int(o["id"]))
    return hechas


def titulo_de(o: dict) -> str:
    """Título del trabajo: el código de planta y lo que se escribió (o el tipo y el lugar)."""
    t = (o.get("titulo") or "").strip() or f"{TIPOS.get(o.get('tipo'), o.get('tipo') or '')}: {o.get('nombre') or o.get('direccion') or ''}".strip(": ")
    return f"{o['codigo']} // {t}" if o.get("codigo") else t


def _sin_codigo(t: str) -> str:
    return re.sub(r"^\s*P(EXT|INT)-\d{8}-\d{3}\s*(//|[·:-])?\s*", "", t or "").strip()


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


MOTIVOS_UBIC = {"sin_ubicacion": "No tenía ubicación", "mal_ubicada": "Estaba mal ubicada", "mudanza": "El cliente se mudó",
                "otro_punto": "Equipo en otro punto de la casa"}


def _servicios_cli(cid: int) -> list[dict]:
    if not cid:
        return []
    return [dict(x) for x in filas("SELECT s.id, s.descripcion, s.pppuser, s.coordenadas, s.direccion, '' estado, p.plan FROM tblservicios s "
                                   "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:c ORDER BY s.id", c=int(cid))]


def _dist_m(a: str, b: str):
    import math
    try:
        (la1, lo1), (la2, lo2) = [tuple(float(v) for v in x.split(",")[:2]) for x in (a, b)]
    except Exception:  # noqa: BLE001
        return None
    k = math.pi / 180
    h = math.sin((la2 - la1) * k / 2) ** 2 + math.cos(la1 * k) * math.cos(la2 * k) * math.sin((lo2 - lo1) * k / 2) ** 2
    return round(2 * 6371000 * math.asin(math.sqrt(h)))


def _gps_cliente(cid: int, sid: int = 0) -> str:
    if not cid:
        return ""
    g = (valor("SELECT coordenadas FROM tblservicios WHERE id=:s AND idcliente=:c AND coordenadas LIKE '%,%'", s=int(sid), c=int(cid)) if sid else None) \
        or valor("SELECT coordenadas FROM tblservicios WHERE idcliente=:c AND coordenadas LIKE '%,%' ORDER BY id DESC LIMIT 1", c=int(cid))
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
    d = {"titulo": titulo_de(o)[:250], "estado": T_ESTADO.get(o["estado"], 0),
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
    avisos = []  # (orden, evento): se avisan al grupo después de guardar (Julio 18/12)
    with engine.begin() as c:
        # 1. tareas de planta creadas directo en Tareas → orden
        for t in c.execute(text(f"SELECT t.*, u.nombre ncli FROM tareas t LEFT JOIN usuarios u ON u.id=t.cliente WHERE t.departamento IN ({lista_dep}) "
                                "AND t.id NOT IN (SELECT tarea_id FROM iw_erp_ordenes WHERE tarea_id IS NOT NULL)")).mappings().all():
            tec = por_login.get(int(t["operador"] or 0))
            est = {1: "cerrada", 2: "en_curso"}.get(int(t["estado"] or 0)) or ("asignada" if tec else "pendiente")
            nueva = c.execute(text("INSERT INTO iw_erp_ordenes (tipo, cliente_id, nombre, direccion, detalle, jefe_planta_id, tecnico_id, estado, fecha_prog, "
                           "creado, asignado, iniciado, cerrado, nota_cierre, tarea_id, coordenadas, titulo) VALUES (:tipo, :cli, :nom, :dir, :det, :jefe, :tec, :est, :fp, "
                           "NOW(), :asig, :ini, :cer, :nota, :tid, :gps, :titulo)"),
                      {"tipo": deps[int(t["departamento"])], "cli": int(t["cliente"] or 0), "nom": (t["ncli"] or t["titulo"] or "")[:180],
                       "dir": (t["direccion"] or "")[:250], "det": ((t["titulo"] or "") + "\n" + (t["descripcion"] or "")).strip()[:3000],
                       "jefe": (jefe_de.get(tec) if jefe_de.get(tec) in jefes else None) or (jefes[0] if len(jefes) == 1 else None),
                       "tec": tec, "est": est, "fp": t["fecha_inicio"],
                       "asig": datetime.now() if tec else None, "ini": datetime.now() if est in ("en_curso", "cerrada") else None,
                       "cer": (t["fecha_fin"] or datetime.now()) if est == "cerrada" else None,
                       "nota": "Cerrada en Tareas" if est == "cerrada" else None, "tid": int(t["id"]), "titulo": _sin_codigo(t["titulo"])[:250],
                       "gps": _gps_ok(t["gps"]) or _gps_cliente(int(t["cliente"] or 0))})
            cod = codigo_en(t["titulo"])
            if cod and cod.startswith(PREFIJO[deps[int(t["departamento"])]]) and nueva.lastrowid and \
                    not c.execute(text("SELECT COUNT(*) FROM iw_erp_ordenes WHERE codigo=:c"), {"c": cod}).scalar():
                c.execute(text("UPDATE iw_erp_ordenes SET codigo=:c WHERE id=:i"), {"c": cod, "i": nueva.lastrowid})
            if est in ("asignada", "pendiente") and nueva.lastrowid:
                avisos.append((int(nueva.lastrowid), "asignada" if est == "asignada" else "creada"))
        # 2. órdenes abiertas con tarea: operador, en curso, cerrado o tarea eliminada
        for o in c.execute(text("SELECT o.id, o.estado, o.tecnico_id, o.coordenadas, o.titulo, o.codigo, t.titulo ttit, t.id tid, t.estado test, t.operador, t.fecha_fin, t.gps "
                                "FROM iw_erp_ordenes o "
                                "LEFT JOIN tareas t ON t.id=o.tarea_id WHERE o.tarea_id IS NOT NULL "
                                "AND o.estado IN ('pendiente','asignada','en_curso')")).mappings().all():
            if o["tid"] is None:
                c.execute(text("UPDATE iw_erp_ordenes SET estado='anulada', cerrado=NOW(), nota_cierre='Tarea eliminada en Tareas' WHERE id=:i"), {"i": o["id"]})
                continue
            sets = {}
            tt = _sin_codigo(o["ttit"])
            if o["codigo"] and tt and tt != (o["titulo"] or "") and "(orden ERP Nº" not in tt:  # el título que se cambie en Tareas
                sets["titulo"] = tt[:250]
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
                if sets.get("estado") or "tecnico_id" in sets:
                    avisos.append((int(o["id"]), sets.get("estado") or "asignada"))
    nuevas = codificar()
    for oid_ in nuevas:
        _a_tarea(oid_)  # el código va al inicio del título de la tarea
    for oid_, ev in avisos:
        avisar_orden(None, oid_, ev, "Desde Tareas")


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
    from . import rrhh
    cond = " AND " + rrhh.A_CARGO_SQL if jefe_id else ""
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


SELECT = ("SELECT o.*, t.nombre ntecnico, t.operador_id tec_login, j.nombre njefe, l.username ncreador, "
          "(SELECT uc.cedula FROM usuarios uc WHERE uc.id=o.cliente_id) cli_doc FROM iw_erp_ordenes o "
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
    ver = q.get("ver") if q.get("ver") in ("abiertas", "cerradas", "todas", "cambios") else "abiertas"
    cambios, cambios_hoy = (_bandeja_cambios() if coord else ([], []))
    cond = ["1=1"]
    if jefe and not coord:  # bandeja del jefe de planta: lo de planta que le llega y lo de sus técnicos
        cond.append(f"(o.tipo IN ('planta_externa','planta_interna') AND (o.jefe_planta_id IS NULL OR o.jefe_planta_id={int(jefe['id'])}) "
                    f"OR o.tecnico_id IN (SELECT id FROM iw_crm_personal WHERE jefe_id={int(jefe['id'])}) "
                    f"OR o.tecnico_id IN (SELECT personal_id FROM iw_rrhh_jefe_apoyo WHERE jefe_id={int(jefe['id'])}))")
    if ver == "abiertas":
        cond.append("o.estado IN ('pendiente','asignada','en_curso')")
    elif ver == "cerradas":
        cond.append("o.estado IN ('cerrada','anulada')")
    elif ver == "cambios":
        cond.append("0")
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
        o["puede_eliminar"] = puede_eliminar(request, o, jefe)
        if o["estado"] == "asignada" and "Reprogramada por el técnico:" in (o.get("detalle") or ""):
            o["reprog"] = (o["detalle"] or "").rsplit("Reprogramada por el técnico:", 1)[1].strip()[:200]
        o["puede_reabrir"] = puede_reabrir_plazo(o) and (coord or (bool(jefe) and o["tipo"] in DE_PLANTA))
        if o.get("ubic_estado") == "pendiente" and o.get("ubic_nueva"):
            o["ubic_ntec"] = valor("SELECT nombre FROM login WHERE id=:i", i=int(o["ubic_por"] or 0)) or ""
            o["ubic_motivo_txt"] = MOTIVOS_UBIC.get(o["ubic_motivo"] or "", "")
            o["ubic_dist"] = _dist_m(o["ubic_anterior"], o["ubic_nueva"]) if o["ubic_anterior"] else None
            svs = _servicios_cli(int(o["cliente_id"] or 0))
            sid = int(o.get("servicio_id") or 0) or (int(svs[0]["id"]) if len(svs) == 1 else 0)
            for x in svs:
                x["txt"] = f"Nº {x['id']} · {x['plan'] or x['descripcion'] or ''} · {x['pppuser'] or ''}".strip(" ·")
                x["es_orden"] = int(x["id"]) == sid
                x["dist"] = _dist_m(x["coordenadas"], o["ubic_nueva"]) if "," in (x["coordenadas"] or "") else None
                x["coordenadas"] = x["coordenadas"] if "," in (x["coordenadas"] or "") else ""
            o["ubic_svs"] = svs
    return vc._pagina(request, "erp_ordenes.html", f_cats=fotos.CATEGORIAS, volver_url=str(request.url.path) + ("?" + request.url.query if request.url.query else ""), titulo="Órdenes de trabajo" if coord else "Bandeja de planta", ordenes=ordenes,
                      ver=ver, cambios=cambios, cambios_hoy=cambios_hoy, motivos_cambio=MOTIVOS_CAMBIO, tipo=tipo, tipos=TIPOS, bandeja=bandeja, de_planta=DE_PLANTA, prioridades=PRIORIDADES, coord=coord, jefe=jefe,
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
            sid = g("servicio_id")
            if sid.isdigit() and any(int(x["id"]) == int(sid) for x in _servicios_cli(int(u["id"]))):
                d["servicio_id"] = int(sid)
            d["coordenadas"] = d["coordenadas"] or _gps_cliente(int(u["id"]), int(d.get("servicio_id") or 0))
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
            codificar()
            _a_tarea(oid)
        from . import crud
        crud.log(d["cliente_id"], vc._op(request), f"Orden de trabajo Nº {oid} creada: {TIPOS[tipo]}"
                 + (" (a la bandeja de planta)" if tipo in DE_PLANTA else ""))
    except ValueError as e:
        return vc._ir(BASE, error=str(e))
    avisar_orden(request, oid, "asignada" if d.get("tecnico_id") else "creada")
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
    avisar_orden(request, oid, "asignada")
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
        _al_ticket(oid, vc._op(request), f"Orden de trabajo Nº {oid} anulada por coordinación" + (f": {motivo}" if motivo else ""))
        avisar_orden(request, oid, "anulada")
    return vc._ir(BASE, ok=f"Orden Nº {oid} anulada") if n else vc._ir(BASE, error="La orden ya estaba cerrada")


@r.post(BASE + "/{oid:int}/reabrir")
async def reabrir(request: Request, oid: int):
    """Orden cerrada por error (Julio 18/12): vuelve a «Asignada» al mismo técnico, con nueva fecha si se indica.
    Coordinación reabre cualquiera; el jefe de planta, las de planta. Lo hecho (fotos, materiales) se queda en la orden."""
    from . import crud
    tablas()
    coord, jefe, _me = _quien(request)
    form = await request.form()
    volver = str(form.get("volver") or "") or BASE
    volver = volver if volver.startswith("/erp/") else BASE
    o = fila("SELECT * FROM iw_erp_ordenes WHERE id=:i", i=oid)
    if not o or o["estado"] != "cerrada":
        return vc._ir(volver, error="Solo se reabre una orden cerrada")
    if not (coord or (jefe and o["tipo"] in DE_PLANTA)):
        return vc._ir(volver, error="No puedes reabrir esta orden")
    if not puede_reabrir_plazo(o):
        return vc._ir(volver, error="Solo se reabre hasta 72 horas después de cerrada")
    motivo = " ".join(str(form.get("motivo") or "").split())[:300]
    if not motivo:
        return vc._ir(volver, error="Escribe por qué se reabre")
    fp = _fecha(form.get("fecha_prog")) or o["fecha_prog"]
    # Julio 18/12: al reabrir se puede dejar al mismo técnico o pasarla a otro
    tid = int(form.get("tecnico_id") or 0) if str(form.get("tecnico_id") or "").isdigit() else 0
    tid = tid or int(o["tecnico_id"] or 0)
    from . import acceso
    if tid != int(o["tecnico_id"] or 0) and jefe and o["tipo"] in DE_PLANTA and not acceso.es_libre(request.state.op) \
            and tid not in {int(x["id"]) for x in _tecnicos(int(jefe["id"]))}:
        return vc._ir(volver, error="Ese técnico no es de tu equipo")
    otro = tid != int(o["tecnico_id"] or 0)
    o = {**o, "tecnico_id": tid or None}
    quien = valor("SELECT nombre FROM login WHERE id=:i", i=vc._op(request)) or ""
    nota = f"[{datetime.now():%d/%m %H:%M}] Reabierta por {quien}: {motivo}. Cierre anterior: {o['nota_cierre'] or '-'}"
    if otro:
        nota += f". Pasa a {valor('SELECT nombre FROM iw_crm_personal WHERE id=:i', i=tid) or 'otro técnico'}"
    with engine.begin() as c:
        c.execute(text("UPDATE iw_erp_ordenes SET estado=:e, cerrado=NULL, cerrado_por=NULL, iniciado=NULL, nota_cierre=NULL, fecha_prog=:fp, "
                       "tecnico_id=:t, asignado=IF(:otro, NOW(), asignado), detalle=CONCAT(COALESCE(detalle,''), :n) WHERE id=:i"),
                  {"e": "asignada" if o["tecnico_id"] else "pendiente", "fp": fp, "t": o["tecnico_id"], "otro": 1 if otro else 0,
                   "n": "\n\n" + nota, "i": oid})
    _a_tarea(oid)
    crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden Nº {oid} reabierta: {motivo}"[:500])
    avisar_orden(request, oid, "asignada" if o["tecnico_id"] else "creada", f"Reabierta: {motivo}")
    return vc._ir(volver, ok=f"Orden Nº {oid} reabierta" + (f" y reprogramada para el {fp:%d/%m %H:%M}" if fp and fp != o["fecha_prog"] else ""))


def puede_reabrir_plazo(o: dict) -> bool:
    """Reabrir: hasta 72 h después del cierre (Julio 18/12; eliminar es 48 h desde que se crea)."""
    return bool(o and o.get("estado") == "cerrada" and o.get("cerrado") and datetime.now() - o["cerrado"] <= timedelta(hours=72))


def puede_eliminar(request, o: dict, jefe=None) -> bool:
    """Eliminar una orden (Julio 18/12): solo el jefe de planta (y el administrador), en sus órdenes de planta y hasta 48 h de creada."""
    from . import acceso
    if not o or o.get("tipo") not in DE_PLANTA or not o.get("creado") or datetime.now() - o["creado"] > timedelta(hours=48):
        return False
    if acceso.es_libre(request.state.op):
        return True
    return bool(jefe) and o.get("jefe_planta_id") in (None, int(jefe["id"]))


@r.post(BASE + "/{oid:int}/eliminar")
async def eliminar(request: Request, oid: int):
    import os
    from . import crud, fotos, kardex
    tablas()
    _c, jefe, _me = _quien(request)
    form = await request.form()
    volver = str(form.get("volver") or "") or BANDEJA
    volver = volver if volver.startswith("/erp/") else BANDEJA
    o = fila("SELECT * FROM iw_erp_ordenes WHERE id=:i", i=oid)
    if not puede_eliminar(request, o, jefe):
        return vc._ir(volver, error="Solo el jefe de planta elimina órdenes de planta, y hasta 48 horas después de creadas")
    if kardex.materiales_de("orden", oid):
        return vc._ir(volver, error="Esta orden tiene materiales liquidados: quítalos primero en «Materiales usados» para devolverlos al stock")
    for f in filas("SELECT archivo FROM iw_erp_fotos WHERE tipo='orden' AND ref_id=:i", i=oid):
        try:
            os.remove(os.path.join(fotos.CARPETA, f["archivo"]))
        except OSError:
            pass
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_erp_fotos WHERE tipo='orden' AND ref_id=:i"), {"i": oid})
        if o.get("tarea_id"):
            c.execute(text("DELETE FROM tareas WHERE id=:t"), {"t": o["tarea_id"]})
        c.execute(text("DELETE FROM iw_erp_ordenes WHERE id=:i"), {"i": oid})
    crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden de trabajo Nº {oid} ({TIPOS.get(o['tipo'], o['tipo'])}) eliminada")
    return vc._ir(volver, ok=f"Orden Nº {oid} eliminada")


# ---------------------------------------------------------------- lado del técnico
def del_tecnico(lid: int) -> list[dict]:
    """Órdenes abiertas del técnico (por su usuario) para su agenda."""
    tablas()
    sincronizar_tareas()
    pid = personal_de_login(lid)
    if not pid:
        return []
    return [_decorar(x) for x in filas(SELECT + "WHERE o.tecnico_id=:p AND o.estado IN ('asignada','en_curso') "
                                        "ORDER BY o.estado='en_curso' DESC, FIELD(o.prioridad,'urgente','alta','normal'), o.fecha_prog IS NULL, o.fecha_prog",
                                        p=int(pid))]


def _mia(request, oid):
    o = fila("SELECT * FROM iw_erp_ordenes WHERE id=:i", i=oid)
    if not o:
        raise ValueError("La orden no existe")
    pid = personal_de_login(vc._op(request))
    coord, _j, _m = _quien(request)
    if not coord and (not pid or int(o["tecnico_id"] or 0) != int(pid)):
        raise ValueError("Esta orden no está asignada a ti")
    return o


@r.post(BASE + "/{oid:int}/iniciar")
def iniciar(request: Request, oid: int):
    tablas()
    try:
        o = _mia(request, oid)
        abierta = trabajo_en_curso(pid=int(o["tecnico_id"] or 0), salvo_orden=oid)
        if abierta:
            raise ValueError(f"Primero termina {abierta}: no puedes iniciar otra actividad mientras tengas una en curso")
        with engine.begin() as c:
            n = c.execute(text("UPDATE iw_erp_ordenes SET estado='en_curso', iniciado=NOW() WHERE id=:i AND estado='asignada'"), {"i": oid}).rowcount
        if not n:
            raise ValueError("La orden no está asignada (o ya se inició)")
        _a_tarea(oid)
        _al_ticket(oid, vc._op(request), "Técnico en camino: inició el trabajo.")
    except ValueError as e:
        return vc._ir("/erp/tecnico", error=str(e))
    avisar_orden(request, oid, "en_curso")
    return vc._ir("/erp/tecnico", ok=f"Orden Nº {oid} en curso")


@r.post(BASE + "/{oid:int}/reprogramar")
async def reprogramar(request: Request, oid: int):
    """Julio 19/12: el técnico no pudo atender; nueva fecha con motivo. Sigue asignada a él."""
    tablas()
    f = await request.form()
    try:
        o = _mia(request, oid)
        if o["estado"] not in ("asignada", "en_curso"):
            raise ValueError("Solo se reprograma una orden asignada o en curso")
        motivo = " ".join(str(f.get("motivo") or "").split())[:255]
        if not motivo:
            raise ValueError("Escribe el motivo")
        try:
            fp = datetime.strptime(str(f.get("fecha") or ""), "%Y-%m-%dT%H:%M")
        except ValueError:
            raise ValueError("Elige la nueva fecha y hora") from None
        if fp < datetime.now() - timedelta(minutes=5):
            raise ValueError("La nueva fecha debe ser futura")
        nota = f"[{datetime.now():%d/%m %H:%M}] Reprogramada por el técnico: {motivo}. Nueva fecha {fp:%d/%m/%Y %H:%M}"
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ordenes SET estado='asignada', iniciado=NULL, fecha_prog=:f, "
                           "detalle=CONCAT(COALESCE(detalle,''), IF(COALESCE(detalle,'')='', '', '\n'), :n) WHERE id=:i"),
                      {"f": fp, "n": nota, "i": oid})
        _a_tarea(oid)
        _al_ticket(oid, vc._op(request), nota)
    except ValueError as e:
        return vc._ir("/erp/tecnico", error=str(e))
    avisar_orden(request, oid, "reprogramada", f"Motivo: {motivo} · Nueva fecha {fp:%d/%m/%Y %H:%M}")
    return vc._ir("/erp/tecnico", ok=f"Orden Nº {oid} reprogramada para el {fp:%d/%m %H:%M}")


def _gps_onu_orden(request, oid: int, olt_id, puerto, onu_id, servicio_id) -> None:
    """Julio 18/12: la ubicación que tomó el técnico en la orden va a la ficha de la ONU en InventaOLT (solo su BD, no la OLT)."""
    from . import crud, olt
    try:
        o = fila("SELECT cliente_id, coordenadas, ubic_nueva FROM iw_erp_ordenes WHERE id=:i", i=oid) or {}
        g = o.get("ubic_nueva") or o.get("coordenadas") or ""
        if "," not in g:
            return
        e = olt.ubicacion(int(olt_id), str(puerto), int(onu_id), g, olt.datos_ficha(int(servicio_id or 0)))
        crud.log(int(o.get("cliente_id") or 0), vc._op(request) if request is not None else 0,
                 f"Orden Nº {oid}: ubicación {g} " + ("puesta en la ONU en InventaOLT" if not e else f"no se pudo poner en InventaOLT ({e[:120]})"))
    except Exception:  # noqa: BLE001
        pass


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
        o = fila("SELECT cliente_id, servicio_id, coordenadas FROM iw_erp_ordenes WHERE id=:i", i=oid) or {}
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ordenes SET coordenadas=:g WHERE id=:i"), {"g": g, "i": oid})
            if str(form.get("para_cliente") or "") == "1" and int(o.get("cliente_id") or 0):
                # queda pendiente: coordinación decide a qué servicio del cliente aplicarla
                mot = str(form.get("motivo") or "")
                prec = str(form.get("precision") or "")
                c.execute(text("UPDATE iw_erp_ordenes SET ubic_nueva=:g, ubic_anterior=:a, ubic_prec=:p, ubic_motivo=:m, ubic_nota=:n, ubic_por=:o, "
                               "ubic_fecha=NOW(), ubic_estado='pendiente', ubic_aplico=NULL, ubic_servicios='' WHERE id=:i"),
                          {"g": g, "a": _gps_cliente(int(o["cliente_id"]), int(o.get("servicio_id") or 0)), "p": int(prec) if prec.isdigit() else None,
                           "m": mot if mot in MOTIVOS_UBIC else "", "n": " ".join(str(form.get("nota") or "").split())[:250], "o": vc._op(request), "i": oid})
        _a_tarea(oid)
        x = fila("SELECT onu_nueva, servicio_id FROM iw_erp_ordenes WHERE id=:i", i=oid) or {}
        if x.get("onu_nueva"):
            from . import olt
            a_ = next((y for y in olt.datos(False).get("onus", []) if (y.get("sn") or "").upper() == x["onu_nueva"].upper()), None)
            if a_:
                _gps_onu_orden(request, oid, a_["olt_id"], a_["puerto"], a_["onu_id"], x.get("servicio_id"))
    except ValueError as e:
        return vc._ir(volver, error=str(e))
    return vc._ir(volver, ok=f"Ubicación de la orden Nº {oid} guardada")


# ---------------------------------------------------------------- aviso al grupo de técnicos (Julio, 18/12)
EVENTOS_ORDEN = {"creada": "Orden creada sin técnico", "asignada": "Técnico asignado", "en_curso": "Técnico inició", "cerrada": "Cerrada", "anulada": "Anulada",
                 "cambio_pedido": "Cambio de equipo solicitado", "cambio_aprobado": "Cambio de equipo aprobado",
                 "cambio_rechazado": "Cambio de equipo rechazado", "cambio_hecho": "Equipo reemplazado", "reprogramada": "Reprogramada por el técnico"}
_EMO_O = {"creada": "🆕", "asignada": "👷", "en_curso": "🔧", "cerrada": "✅", "anulada": "❌", "cambio_pedido": "🔁", "cambio_aprobado": "👍",
          "cambio_rechazado": "✋", "cambio_hecho": "🔄", "reprogramada": "📅"}


_EVENTOS_NUEVOS = {"reprogramada"}


def eventos_orden() -> list[str]:
    from . import crud
    ev = crud.ajustes_leer(["iw_erp_tg_ordenes"])["iw_erp_tg_ordenes"]
    if not ev:
        return list(EVENTOS_ORDEN)
    partes = ev.split(",")
    # eventos agregados después de guardar la configuración (p. ej. «reprogramada», 19/12) quedan activos salvo que se desmarquen
    nuevos = [e for e in EVENTOS_ORDEN if e not in partes and "-" + e not in partes and e in _EVENTOS_NUEVOS]
    return [e for e in partes if e in EVENTOS_ORDEN] + nuevos


def conf_planta() -> dict:
    """Grupo de Telegram de planta (PEXT/PINT, Julio 18/12): las órdenes de planta externa e interna van ahí y no al de técnicos.
    Usa el mismo bot del grupo de técnicos (o el de Cloud)."""
    from . import crud
    chat = (crud.ajustes_leer(["iw_erp_tgp_chat"])["iw_erp_tgp_chat"] or "").strip()
    t = vc._tg_conf()
    token = t["token"] or vc._bot_cloud()
    return {"chat": chat, "token": token, "activo": bool(chat and token)}


def avisar_orden(request, oid: int, evento: str, extra: str = ""):
    """Avisa al mismo grupo de técnicos de las instalaciones, en segundo plano. Nunca frena la operación.
    Las de planta externa / interna van al grupo de planta (PEXT/PINT) si está configurado."""
    import html
    import threading
    try:
        if evento not in eventos_orden():
            return
        o = fila(SELECT + "WHERE o.id=:i", i=oid)
        if not o:
            return
        conf = vc._tg_conf()
        if o["tipo"] in DE_PLANTA:
            cp = conf_planta()
            if cp["activo"]:
                conf = cp
        if not conf["activo"]:
            return
        e = html.escape
        lin = [f"<b>{_EMO_O.get(evento, '•')} {e(TIPOS.get(o['tipo'], o['tipo']))} · Orden Nº {oid} · {e(EVENTOS_ORDEN[evento])}</b>"]
        if o.get("codigo"):
            lin.append(f"<b>{e(titulo_de(o))}</b>")
        if o["prioridad"] != "normal":
            lin.append(f"<b>Prioridad:</b> {e(o['prioridad'].upper())}")
        lin.append(f"<b>{'Cliente' if o['cliente_id'] else 'Para / lugar'}:</b> {e(o['nombre'] or '')}" + (f" (Nº {o['cliente_id']})" if o["cliente_id"] else ""))
        if o["cliente_id"]:  # Julio 21/12: DNI o RUC del cliente en el aviso
            doc = "".join(str(valor("SELECT cedula FROM usuarios WHERE id=:i", i=o["cliente_id"]) or "").split())
            if doc:
                lin.append(f"<b>{'RUC' if len(doc) == 11 else 'DNI' if len(doc) == 8 else 'DNI / RUC'}:</b> {e(doc)}")
        if o["telefono"]:
            lin.append(f"<b>Teléfono:</b> {e(o['telefono'])}")
        if o["direccion"]:
            lin.append(f"<b>Dirección:</b> {e(o['direccion'])}")
        if o["coordenadas"]:
            lin.append(f"<b>Ubicación:</b> https://maps.google.com/?q={e(o['coordenadas'])}")
        if o["fecha_prog"] and evento in ("creada", "asignada"):
            lin.append(f"<b>Fecha:</b> {o['fecha_prog']:%d/%m/%Y %H:%M}")
        if o["ntecnico"]:
            lin.append(f"<b>Técnico:</b> {e(o['ntecnico'])}")
        if evento in ("creada", "asignada") and o["detalle"]:
            lin.append(f"<b>Trabajo:</b> {e(o['detalle'][:400])}")
        if evento in ("cerrada", "anulada") and o["nota_cierre"]:
            lin.append(f"<b>{'Qué se hizo' if evento == 'cerrada' else 'Motivo'}:</b> {e(o['nota_cierre'][:400])}")
        if evento.startswith("cambio_") and o.get("cambio_motivo"):
            lin.append(f"<b>Motivo:</b> {e(MOTIVOS_CAMBIO.get(o['cambio_motivo'], o['cambio_motivo']))}"
                       + (f" · {e(o['cambio_nota'][:300])}" if o.get("cambio_nota") else ""))
        if extra:
            lin.append(f"<i>{e(extra[:300])}</i>")
        quien = (valor("SELECT nombre FROM login WHERE id=:i", i=vc._op(request)) or "") if request is not None else "Inventa ISP"
        lin.append(f"Por: {e(quien)}")
        texto = "\n".join(lin)
        corto = [f"<b>{_EMO_O.get(evento, '•')} {e(EVENTOS_ORDEN[evento])}</b>"]
        if o["ntecnico"] and evento in ("asignada", "en_curso"):
            corto.append(f"<b>Técnico:</b> {e(o['ntecnico'])}")
        if o["fecha_prog"] and evento == "asignada":
            corto.append(f"<b>Fecha:</b> {o['fecha_prog']:%d/%m/%Y %H:%M}")
        if evento in ("cerrada", "anulada") and o["nota_cierre"]:
            corto.append(f"<b>{'Qué se hizo' if evento == 'cerrada' else 'Motivo'}:</b> {e(o['nota_cierre'][:400])}")
        if evento.startswith("cambio_") and o.get("cambio_motivo"):
            corto.append(f"<b>Motivo:</b> {e(MOTIVOS_CAMBIO.get(o['cambio_motivo'], o['cambio_motivo']))}")
        if extra:
            corto.append(f"<i>{e(extra[:300])}</i>")
        corto.append(f"Por: {e(quien)}")
        corto = "\n".join(corto)
        threading.Thread(target=lambda: vc.tg_hilo(conf["token"], conf["chat"], f"orden:{oid}", texto, corto), daemon=True).start()
    except Exception:  # noqa: BLE001
        pass


@r.post(BASE + "/{oid:int}/ubicacion/{accion:str}")
async def ubicacion_cliente(request: Request, oid: int, accion: str):
    """Coordinación aplica la ubicación que tomó el técnico a uno o varios servicios del cliente, o la descarta."""
    from . import crud
    tablas()
    form = await request.form()
    volver = str(form.get("volver") or "") or BASE
    if not volver.startswith("/erp/"):
        volver = BASE
    coord, _j, _m = _quien(request)
    o = fila("SELECT * FROM iw_erp_ordenes WHERE id=:i", i=oid)
    if not coord or not o or accion not in ("aplicar", "descartar"):
        return vc._ir(volver, error="Solo coordinación aplica la ubicación al servicio del cliente")
    if o["ubic_estado"] != "pendiente" or not o["ubic_nueva"]:
        return vc._ir(volver, error="Esa ubicación ya fue revisada")
    cid = int(o["cliente_id"] or 0)
    if accion == "descartar":
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ordenes SET ubic_estado='descartada', ubic_aplico=:u WHERE id=:i"), {"u": vc._op(request), "i": oid})
        crud.log(cid, vc._op(request), f"Orden Nº {oid}: ubicación del técnico {o['ubic_nueva']} descartada")
        return vc._ir(volver, ok=f"Ubicación de la orden Nº {oid} descartada")
    propios = {int(x["id"]): x for x in _servicios_cli(cid)}
    sel = [int(x) for x in form.getlist("servicio") if str(x).isdigit() and int(x) in propios]
    if not sel:
        return vc._ir(volver, error="Marca al menos un servicio")
    with engine.begin() as c:
        for sid in sel:
            c.execute(text("UPDATE tblservicios SET coordenadas=:g WHERE id=:s AND idcliente=:c"), {"g": o["ubic_nueva"], "s": sid, "c": cid})
        c.execute(text("UPDATE iw_erp_ordenes SET ubic_estado='aplicada', ubic_aplico=:u, ubic_servicios=:s WHERE id=:i"),
                  {"u": vc._op(request), "s": ",".join(map(str, sel)), "i": oid})
    tec = valor("SELECT nombre FROM login WHERE id=:i", i=int(o["ubic_por"] or 0)) or ""
    for sid in sel:
        crud.log(cid, vc._op(request), f"Servicio Nº {sid}: ubicación {propios[sid]['coordenadas'] or 'vacía'} → {o['ubic_nueva']} "
                                       f"(tomada por {tec} en la orden Nº {oid}" + (f", {MOTIVOS_UBIC.get(o['ubic_motivo'])}" if o["ubic_motivo"] else "") + ")")
    return vc._ir(volver, ok=f"Ubicación aplicada a {len(sel)} servicio(s)")


@r.get(BASE + "/cliente.json")
def cliente_json(request: Request, q: str = ""):
    """Buscador de la cartera para «Nueva orden de trabajo»: DNI, Nº o nombre."""
    from fastapi.responses import JSONResponse
    coord, _j, _m = _quien(request)
    q = " ".join(q.split())[:60]
    if not coord or len(q) < 3:
        return JSONResponse([])
    if q.isdigit():
        rows = filas("SELECT id, nombre, cedula, direccion_principal, movil, telefono, estado FROM usuarios WHERE id=:i OR cedula LIKE :c "
                     "ORDER BY id=:i DESC, cedula=:q DESC LIMIT 8", i=int(q), c=q + "%", q=q)
    else:
        rows = filas("SELECT id, nombre, cedula, direccion_principal, movil, telefono, estado FROM usuarios WHERE nombre LIKE :n "
                     "ORDER BY estado='ACTIVO' DESC, nombre LIMIT 8", n="%" + q.replace("%", "") + "%")
    out = []
    for u in rows:
        sv = _servicios_cli(int(u["id"]))
        out.append({"id": int(u["id"]), "nombre": u["nombre"] or "", "dni": u["cedula"] or "", "direccion": u["direccion_principal"] or "",
                    "telefono": " / ".join(x for x in (u["movil"], u["telefono"]) if x), "estado": u["estado"] or "",
                    "servicios": [{"id": int(x["id"]), "txt": f"Nº {x['id']} · {x['plan'] or x['descripcion'] or ''} · {x['pppuser'] or ''}".strip(" ·"),
                                   "gps": x["coordenadas"] if "," in (x["coordenadas"] or "") else "", "dir": x["direccion"] or "", "estado": x["estado"] or ""}
                                  for x in sv]})
    return JSONResponse(out)


@r.post(BASE + "/{oid:int}/cerrar")
async def cerrar(request: Request, oid: int):
    tablas()
    form = await request.form()
    try:
        o = _mia(request, oid)
        nota = (form.get("nota") or "").strip()[:3000]
        if not nota:
            raise ValueError("Escribe qué se hizo para cerrar la orden")
        if o["tipo"] in DE_PLANTA and o["estado"] != "en_curso":  # Julio 18/12: primero Iniciar
            raise ValueError("Pulsa Iniciar antes de cerrar el trabajo")
        if o["tipo"] in DE_PLANTA:  # Julio 18/12: las labores de planta liquidan materiales al cerrar
            from . import kardex
            if kardex.materiales_de("orden", oid):
                nota += " · Materiales liquidados"
            elif str(form.get("sin_materiales") or "") == "1":
                nota += " · Sin materiales"
            else:
                raise ValueError("Registra los materiales usados (se descuentan de tu stock) o marca «No usé materiales» para cerrar")
        wifi = _wifi_form(form) if o["tipo"] != "recojo" else {}
        if o["tipo"] == "recojo":
            from . import recojo
            falta = recojo.pendientes_de_marcar(oid)
            if falta:
                raise ValueError(f"Marca los equipos en «Equipos a recoger» (faltan {falta}) antes de cerrar")
            rs = recojo.items(oid)
            nota += " · Recogidos: " + str(sum(1 for x in rs if x["estado"] in ("recogido", "danado"))) + \
                f" · No entregó: {sum(1 for x in rs if x['estado'] == 'no_entrego')}"
        if o["tipo"] == "cambio_equipo" or o.get("onu_nueva"):  # lo cierra el técnico con el WiFi nuevo; el estado de la ONU queda solo como dato (Julio 07/12)
            if not wifi.get("onu_ssid_wifi") or not wifi.get("onu_password_wifi"):
                raise ValueError("Anota el WiFi nuevo (nombre y clave) para cerrar el cambio de equipo")
            if o.get("onu_nueva"):
                est = estado_onu(o["onu_nueva"])
                nota += f" · ONU {o['onu_nueva']}: {est.get('texto') or 'sin datos'}"
        if wifi:
            sid = _servicio_orden(o)
            if not sid:
                raise ValueError("El cliente no tiene servicio donde guardar el WiFi")
            with engine.begin() as c:
                c.execute(text("UPDATE tblservicios SET " + ", ".join(f"{k}=:{k}" for k in wifi) + " WHERE id=:s"), {**wifi, "s": sid})
            nota += " · WiFi anotado: " + (wifi.get("onu_ssid_wifi") or "(mismo nombre)")
        with engine.begin() as c:
            n = c.execute(text("UPDATE iw_erp_ordenes SET estado='cerrada', cerrado=NOW(), cerrado_por=:u, nota_cierre=:n, "
                               "iniciado=COALESCE(iniciado, NOW()) WHERE id=:i AND estado IN ('asignada','en_curso')"),
                          {"u": vc._op(request), "n": nota, "i": oid}).rowcount
        if not n:
            raise ValueError("La orden ya estaba cerrada")
        _a_tarea(oid)
        from . import crud
        crud.log(o["cliente_id"], vc._op(request), f"Orden de trabajo Nº {oid} cerrada ({TIPOS.get(o['tipo'], o['tipo'])}): {nota[:200]}")
        _al_ticket(oid, vc._op(request), f"Trabajo terminado: {nota}", cerrar=True)
    except ValueError as e:
        return vc._ir("/erp/tecnico", error=str(e))
    avisar_orden(request, oid, "cerrada")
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


# ---------------------------------------------------------------- tickets de soporte → órdenes (Julio 07/12)
def _al_ticket(oid: int, op: int, txt: str, cerrar: bool = False):
    """Anota en el ticket de soporte vinculado (si hay) lo que pasa con la orden; al cerrar la orden se cierra el ticket."""
    import html as _h
    tid = valor("SELECT ticket_id FROM iw_erp_ordenes WHERE id=:i", i=oid)
    if not tid:
        return
    with engine.begin() as c:
        c.execute(text("INSERT INTO ticket (idticket, contenido, adjunto, fecha_hora, idtecnico, state, nota) VALUES (:t, :c, '', NOW(), :o, 1, 0)"),
                  {"t": int(tid), "c": _h.escape(f"[Orden ERP Nº {oid}] {txt}").replace("\n", "<br>"), "o": int(op or 0)})
        c.execute(text("UPDATE soporte SET " + ("estado='cerrado', fecha_cerrado=NOW(), " if cerrar else "estado='respondido', ")
                       + "lastdate=NOW() WHERE id=:i AND estado<>'cerrado'"), {"i": int(tid)})


def trabajo_en_curso(lid: int = 0, pid: int = 0, salvo_venta: int = 0, salvo_orden: int = 0) -> str:
    """Julio 18/12: un técnico no inicia otra actividad mientras tenga una en curso. Devuelve qué tiene abierto ('' si nada).
    lid = usuario (login) del técnico, pid = su ficha de Personal; con uno se busca el otro."""
    if lid and not pid:
        pid = personal_de_login(lid)
    if pid and not lid:
        lid = int(valor("SELECT operador_id FROM iw_crm_personal WHERE id=:p", p=int(pid)) or 0)
    if pid:
        o = fila("SELECT id, tipo FROM iw_erp_ordenes WHERE estado='en_curso' AND tecnico_id=:p AND id<>:x ORDER BY iniciado LIMIT 1", p=int(pid), x=int(salvo_orden))
        if o:
            return f"la orden Nº {o['id']} ({(o['tipo'] or '').replace('_', ' ')})"
    if lid:
        from .tecnico import _cuadrillas_de
        cs = [int(x) for x in _cuadrillas_de(int(lid))] or [0]
        v = fila("SELECT id, nombre FROM iw_erp_ventas WHERE estado='en_curso' AND id<>:x AND (tecnico_id=:l OR cuadrilla_id IN :cs) ORDER BY id LIMIT 1"
                 .replace(":cs", "(" + ",".join(str(c) for c in cs) + ")"), l=int(lid), x=int(salvo_venta))
        if v:
            return f"la instalación Nº {v['id']}" + (f" de {v['nombre']}" if v.get("nombre") else "")
    return ""


def personal_de_login(lid: int) -> int:
    """Ficha (iw_crm_personal) del usuario técnico: por operador_id o por el acceso ERP."""
    return int(valor("SELECT id FROM iw_crm_personal WHERE operador_id=:o AND interno=0 LIMIT 1", o=int(lid))
               or valor("SELECT personal_id FROM iw_erp_acceso WHERE login_id=:o AND personal_id IS NOT NULL LIMIT 1", o=int(lid)) or 0)


def desde_ticket(tid: int, tipo: str, op: int) -> str:
    """Crea (o reasigna) la orden de trabajo del ticket cuando tiene técnico ERP. Devuelve un texto para el aviso."""
    tablas()
    s = fila("SELECT s.*, u.nombre unombre, u.direccion_principal, u.movil, u.telefono utel FROM soporte s "
             "LEFT JOIN usuarios u ON u.id=s.idcliente WHERE s.id=:i", i=int(tid))
    if not s or not int(s["idsoporte"] or 0) or s["estado"] == "cerrado":
        return ""
    pid = personal_de_login(int(s["idsoporte"]))
    if not pid:
        return "el técnico elegido no es técnico del ERP: no se creó orden"
    tipo = tipo if tipo in TIPOS_TICKET else "averia"
    fv = str(s["fechavisita"] or "")
    fecha = None
    if fv and not fv.startswith("0000"):
        try:
            fecha = datetime.fromisoformat(fv[:10] + (" 14:00" if "TARDE" in (s["turno"] or "").upper() else " 09:00"))
        except ValueError:
            fecha = None
    ya = fila("SELECT id, tecnico_id, estado FROM iw_erp_ordenes WHERE ticket_id=:t AND estado IN ('pendiente','asignada','en_curso') "
              "ORDER BY id DESC LIMIT 1", t=int(tid))
    if ya:
        sets = {"tecnico_id": pid, "fecha_prog": fecha, "tipo": tipo}
        if int(ya["tecnico_id"] or 0) != pid and ya["estado"] != "en_curso":
            sets.update(estado="asignada", asignado=datetime.now(), asignado_por=int(op))
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ordenes SET " + ", ".join(f"{k}=:{k}" for k in sets) + " WHERE id=:i"), {**sets, "i": ya["id"]})
        return f"orden de trabajo Nº {ya['id']} actualizada"
    import html as _h
    import re as _re
    primero = valor("SELECT contenido FROM ticket WHERE idticket=:t ORDER BY id LIMIT 1", t=int(tid)) or ""
    detalle = (s["asunto"] or "") + "\n" + _h.unescape(_re.sub(r"<br\s*/?>", "\n", _re.sub(r"</p>", "\n", primero)))
    detalle = _re.sub(r"<[^>]+>", "", detalle).strip()
    d = {"tipo": tipo, "cliente_id": int(s["idcliente"] or 0), "nombre": (s["unombre"] or "")[:180], "direccion": (s["direccion_principal"] or "")[:250],
         "telefono": (s["movil"] or s["utel"] or "")[:60], "detalle": f"Ticket #{tid}: {detalle}"[:3000],
         "prioridad": "alta" if int(s["prioridad"] or 0) >= 3 else "normal", "tecnico_id": pid, "estado": "asignada",
         "fecha_prog": fecha, "creado_por": int(op), "asignado": datetime.now(), "asignado_por": int(op),
         "coordenadas": _gps_cliente(int(s["idcliente"] or 0)), "ticket_id": int(tid)}
    with engine.begin() as c:
        oid = c.execute(text(f"INSERT INTO iw_erp_ordenes ({', '.join(d)}) VALUES ({', '.join(':' + k for k in d)})"), d).lastrowid
    from . import crud
    crud.log(d["cliente_id"], int(op), f"Orden de trabajo Nº {oid} creada desde el ticket #{tid}: {TIPOS[tipo]}")
    return f"orden de trabajo Nº {oid} creada para el técnico"


# ---------------------------------------------------------------- cambio de equipo (reemplazo en InventaOLT)
def estado_onu(sn: str) -> dict:
    """Estado actual de una ONU en InventaOLT por su serie: {en_linea, texto, olt, puerto, onu_id, tipo, ...}."""
    from . import olt
    sn = "".join(ch for ch in str(sn or "").upper() if ch.isalnum())
    try:
        onus = olt.datos(forzar=True)["onus"]
    except Exception as e:  # noqa: BLE001
        return {"en_linea": False, "texto": f"no se pudo consultar InventaOLT: {e}"}
    o = next((x for x in onus if (x.get("sn") or "").strip().upper().replace("-", "") == sn), None)
    if not o:
        return {"en_linea": False, "texto": "no aparece en InventaOLT"}
    est = str(o.get("estado") or "")
    ok = est.lower() in ("working", "online", "en línea", "en linea", "activa", "ok")
    return {"en_linea": ok, "texto": est + (f", señal {o.get('senal')} dBm" if o.get("senal") not in (None, "") else ""), **dict(o)}


def _onu_actual(o, sn_ant: str = "") -> dict | None:
    """ONU vinculada al servicio del cliente de la orden (la del primer servicio que tenga una en InventaOLT)."""
    from . import olt
    if not o["cliente_id"]:
        return None
    sns = filas("SELECT v.sn, v.servicio_id FROM iw_onu_vinculo v WHERE v.idcliente=:c", c=int(o["cliente_id"]))
    sns += [{"sn": x["onu_sn"], "servicio_id": x["id"]} for x in
            filas("SELECT id, onu_sn FROM tblservicios WHERE idcliente=:c AND onu_sn<>''", c=int(o["cliente_id"]))]
    lista = olt.datos(forzar=True)["onus"]
    onus = {(x.get("sn") or "").strip().upper().replace("-", ""): x for x in lista}
    # cliente con varios servicios (Julio 22/12): manda la serie que escaneó el técnico, luego el servicio de la orden, luego el primero
    ant_ = "".join(ch for ch in str(sn_ant or "").upper() if ch.isalnum())
    limpia = lambda x: "".join(ch for ch in str(x["sn"] or "").upper() if ch.isalnum())  # noqa: E731
    sns.sort(key=lambda x: (not (ant_ and limpia(x) == ant_), not (int(o.get("servicio_id") or 0) and int(x["servicio_id"] or 0) == int(o["servicio_id"]))))
    for x in sns:
        k = "".join(ch for ch in str(x["sn"] or "").upper() if ch.isalnum())
        if k in onus:
            return {**dict(onus[k]), "sn": k, "servicio_id": int(x["servicio_id"])}
    # Julio 18/12 (cliente 179): el servicio no tiene la serie anotada, pero InventaOLT sí tiene la ONU ligada al cliente/servicio
    sid = int(o.get("servicio_id") or 0)
    propias = [x for x in lista if int(x.get("idcliente") or 0) == int(o["cliente_id"]) and int(x.get("servicio_id") or 0)]
    if sid:
        propias = [x for x in propias if int(x["servicio_id"]) == sid] or propias
    if len(propias) == 1:
        x = propias[0]
        return {**dict(x), "sn": "".join(ch for ch in str(x.get("sn") or "").upper() if ch.isalnum()), "servicio_id": int(x["servicio_id"])}
    # la serie que escaneó el técnico del equipo que retira: vale si en InventaOLT es de este cliente o no está ligada a nadie
    k = "".join(ch for ch in str(sn_ant or "").upper() if ch.isalnum())
    if len(k) >= 8:
        x = next((y for y in lista if (y.get("sn") or "").strip().upper().replace("-", "") == k), None)
        if x and int(x.get("idcliente") or 0) in (0, int(o["cliente_id"])):
            svs = filas("SELECT id FROM tblservicios WHERE idcliente=:c ORDER BY id", c=int(o["cliente_id"]))
            sid2 = int(x.get("servicio_id") or 0) or sid or (int(svs[0]["id"]) if len(svs) == 1 else 0)
            if sid2:
                return {**dict(x), "sn": k, "servicio_id": sid2}
    return None


@r.get(BASE + "/{oid:int}/equipo.json")
def equipo(request: Request, oid: int, sn: str = "", ant: str = ""):
    """Para «Reemplazar equipo»: ONU actual del cliente y, si se pasa la serie nueva, si está lista para usarse."""
    from fastapi.responses import JSONResponse
    from . import olt
    tablas()
    try:
        o = _mia(request, oid)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)})
    try:
        act = _onu_actual(o, ant)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"No se pudo consultar InventaOLT: {e}"})
    r_ = {"ok": True, "actual": None, "reemplazado": bool(o.get("onu_nueva")), "onu_nueva": o.get("onu_nueva") or "",
          "onu_vieja": o.get("onu_vieja") or ""}
    if o.get("onu_nueva"):
        r_["nueva_estado"] = estado_onu(o["onu_nueva"])
    if act:
        r_["actual"] = {k: act.get(k) for k in ("sn", "olt", "olt_id", "puerto", "onu_id", "tipo", "estado", "senal", "servicio_id")}
        r_["actual"]["pppoe_olt"] = act.get("pppoe_olt")
        if act.get("pppoe_olt") is False:  # Julio 18/12: sin PPPoE en la OLT se usan el usuario y la clave del servicio
            sv = fila("SELECT pppuser, ppppass FROM tblservicios WHERE id=:s", s=int(act["servicio_id"])) or {}
            if sv.get("pppuser") and sv.get("ppppass"):
                r_["actual"]["pppoe_servicio"] = {"usuario": sv["pppuser"], "clave": sv["ppppass"]}
        try:
            r_["tipos"] = sorted({str(x.get("nombre")) for x in (olt._get("/api/v1/tipos_onu") or []) if x.get("nombre")})
        except Exception:  # noqa: BLE001
            r_["tipos"] = []
    sn = "".join(ch for ch in (sn or "").upper() if ch.isalnum())
    if sn:
        ya = estado_onu(sn)
        pend = [p for p in olt.pendientes() if p["sn"] == sn]
        r_["nueva"] = {"sn": sn, "autorizada": ya.get("texto") != "no aparece en InventaOLT" and "no se pudo" not in (ya.get("texto") or ""),
                       "pendiente": pend[0] if pend else None}
    return JSONResponse(r_)


_REEMPLAZANDO: dict = {}


# ---------------------------------------------------------------- pedir cambio de equipo desde una avería (Julio, 18/12)
def cambios_por_aprobar() -> int:
    tablas()
    return int(valor("SELECT COUNT(*) FROM iw_erp_ordenes WHERE cambio_estado='solicitado' AND estado IN ('asignada','en_curso')") or 0)


@r.post(BASE + "/{oid:int}/cambio/pedir")
async def cambio_pedir(request: Request, oid: int):
    """El técnico, en una avería en curso, pide cambiar el equipo del cliente; queda esperando al coordinador."""
    from . import crud
    tablas()
    form = await request.form()
    try:
        o = _mia(request, oid)
        if o["estado"] != "en_curso":
            raise ValueError("Primero pulsa Iniciar")
        if o["tipo"] == "cambio_equipo" or not o["cliente_id"]:
            raise ValueError("Esta orden no admite pedir cambio de equipo")
        if o.get("onu_nueva"):
            raise ValueError("El equipo ya se reemplazó")
        if o.get("cambio_estado") in ("solicitado", "aprobado"):
            raise ValueError("El cambio ya está pedido")
        motivo = str(form.get("motivo") or "")
        nota = " ".join(str(form.get("nota") or "").split())[:500]
        if motivo not in MOTIVOS_CAMBIO:
            raise ValueError("Elige el motivo del cambio")
        if not nota:
            raise ValueError("Escribe en la nota qué revisaste y por qué hay que cambiar el equipo")
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ordenes SET cambio_estado='solicitado', cambio_motivo=:m, cambio_nota=:n, cambio_pedido=NOW(), "
                           "cambio_por=:u, cambio_resuelto=NULL, cambio_resolvio=NULL, cambio_rechazo='', cambio_recordado=NULL WHERE id=:i"),
                      {"m": motivo, "n": nota, "u": vc._op(request), "i": oid})
        txt = f"Cambio de equipo solicitado ({MOTIVOS_CAMBIO[motivo]}): {nota}"
        crud.log(int(o["cliente_id"]), vc._op(request), f"Orden Nº {oid}: {txt}"[:500])
        _al_ticket(oid, vc._op(request), txt)
    except ValueError as e:
        return vc._ir("/erp/tecnico", error=str(e))
    avisar_orden(request, oid, "cambio_pedido")
    return vc._ir("/erp/tecnico", ok="Cambio de equipo pedido: espera la aprobación del coordinador")


@r.post(BASE + "/{oid:int}/cambio/{accion:str}")
async def cambio_resolver(request: Request, oid: int, accion: str):
    """El coordinador aprueba o rechaza el cambio de equipo pedido por el técnico."""
    from . import crud
    tablas()
    form = await request.form()
    volver = BASE + "?ver=cambios"
    if accion not in ("aprobar", "rechazar"):
        return vc._ir(volver, error="Acción no válida")
    if not _quien(request)[0]:
        return vc._ir(volver, error="Solo el coordinador aprueba los cambios de equipo")
    o = fila("SELECT * FROM iw_erp_ordenes WHERE id=:i", i=oid)
    if not o or o["cambio_estado"] != "solicitado":
        return vc._ir(volver, error="Ese pedido de cambio ya no está pendiente")
    motivo = " ".join(str(form.get("motivo") or "").split())[:300]
    if accion == "rechazar" and not motivo:
        return vc._ir(volver, error="Escribe por qué rechazas el cambio")
    est = "aprobado" if accion == "aprobar" else "rechazado"
    with engine.begin() as c:
        n = c.execute(text("UPDATE iw_erp_ordenes SET cambio_estado=:e, cambio_resuelto=NOW(), cambio_resolvio=:u, cambio_rechazo=:r "
                           "WHERE id=:i AND cambio_estado='solicitado'"), {"e": est, "u": vc._op(request), "r": motivo, "i": oid}).rowcount
    if not n:
        return vc._ir(volver, error="Ese pedido de cambio ya no está pendiente")
    txt = "Cambio de equipo aprobado por coordinación" if est == "aprobado" else f"Cambio de equipo rechazado: {motivo}"
    crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden Nº {oid}: {txt}"[:500])
    _al_ticket(oid, vc._op(request), txt)
    avisar_orden(request, oid, "cambio_" + est, "" if est == "aprobado" else f"Motivo: {motivo}")
    return vc._ir(volver, ok=f"Orden Nº {oid}: {txt}")


def _bandeja_cambios():
    """Pedidos de cambio de equipo por aprobar (con la ONU actual según InventaOLT) y los resueltos hoy."""
    pend = filas(SELECT + "WHERE o.cambio_estado='solicitado' AND o.estado IN ('asignada','en_curso') ORDER BY o.cambio_pedido")
    hoy = filas(SELECT.replace("FROM iw_erp_ordenes o ", ", r.nombre nresolvio FROM iw_erp_ordenes o LEFT JOIN login r ON r.id=o.cambio_resolvio ")
                + "WHERE o.cambio_estado IN ('aprobado','rechazado') AND DATE(o.cambio_resuelto)=CURDATE() ORDER BY o.cambio_resuelto DESC")
    for o in pend:
        o["act"] = None
        try:
            a = _onu_actual(o)
            if a:
                est = str(a.get("estado") or "")
                o["act"] = {**{k: a.get(k) for k in ("sn", "tipo", "olt", "puerto", "onu_id", "estado", "senal")},
                            "en_linea": est.lower() in ("working", "online", "en línea", "en linea", "activa", "ok")}
        except Exception:  # noqa: BLE001
            pass
        o["mins"] = int((datetime.now() - o["cambio_pedido"]).total_seconds() // 60) if o.get("cambio_pedido") else 0
    return pend, hoy


def recordar_cambios():
    """Recordatorio al grupo si un pedido de cambio lleva 30 min sin respuesta (una vez cada 30 min por pedido)."""
    tablas()
    for o in filas("SELECT id, cambio_pedido FROM iw_erp_ordenes WHERE cambio_estado='solicitado' AND estado IN ('asignada','en_curso') "
                   "AND cambio_pedido < NOW() - INTERVAL 30 MINUTE AND (cambio_recordado IS NULL OR cambio_recordado < NOW() - INTERVAL 30 MINUTE)"):
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ordenes SET cambio_recordado=NOW() WHERE id=:i"), {"i": o["id"]})
        mins = int((datetime.now() - o["cambio_pedido"]).total_seconds() // 60)
        avisar_orden(None, int(o["id"]), "cambio_pedido", f"⏰ Recordatorio: lleva {mins} min esperando la aprobación del coordinador")


@r.post(BASE + "/{oid:int}/reemplazar")
async def reemplazar(request: Request, oid: int):
    """Pone la ONU nueva en el lugar de la vieja (misma OLT/puerto/ID, mismo PPPoE y configuración) con
    POST /api/v1/onu/cambio accion=reemplazar de InventaOLT; deja anotado el cambio y el motivo en la orden, el ticket y el cliente."""
    import time as _t
    from fastapi.responses import JSONResponse
    from . import crud, olt
    tablas()
    form = await request.form()
    try:
        o = _mia(request, oid)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)})
    if o["tipo"] != "cambio_equipo" and o.get("cambio_estado") != "aprobado":
        return JSONResponse({"ok": False, "error": "El cambio de equipo aún no está aprobado por coordinación"})
    if o["estado"] != "en_curso":
        return JSONResponse({"ok": False, "error": "Primero pulsa Iniciar"})
    if o.get("onu_nueva"):
        return JSONResponse({"ok": False, "error": f"El equipo ya se reemplazó por {o['onu_nueva']}"})
    sn = "".join(ch for ch in str(form.get("sn") or "").upper() if ch.isalnum())
    motivo = str(form.get("motivo") or "")
    nota = " ".join(str(form.get("nota") or "").split())[:500]
    if len(sn) < 8:
        return JSONResponse({"ok": False, "error": "Escanea o escribe la serie de la ONU nueva"})
    if o.get("cambio_estado") == "aprobado":  # ya aprobado: el motivo y la nota son los del pedido (la pantalla no los vuelve a pedir)
        if motivo not in MOTIVOS_CAMBIO:
            motivo = o["cambio_motivo"]
        nota = nota or o.get("cambio_nota") or ""
    vieja = "".join(ch for ch in str(form.get("sn_anterior") or "").upper() if ch.isalnum())
    if len(vieja) < 8:
        return JSONResponse({"ok": False, "error": "Escribe o escanea la serie del equipo que retiras"})
    if motivo not in MOTIVOS_CAMBIO:
        return JSONResponse({"ok": False, "error": "Elige el motivo del cambio"})
    if motivo == "otro" and not nota:
        return JSONResponse({"ok": False, "error": "Escribe el motivo del cambio"})
    if _t.time() - _REEMPLAZANDO.get(oid, 0) < 120:
        return JSONResponse({"ok": False, "error": "El reemplazo ya se está haciendo: espera la respuesta"})
    _REEMPLAZANDO[oid] = _t.time()
    try:
        act = _onu_actual(o, vieja)
        if not act:
            return JSONResponse({"ok": False, "error": f"No encuentro la ONU {vieja} en InventaOLT como de este cliente: revisa la serie o pide a la oficina que la vincule"})
        if vieja != act["sn"]:
            return JSONResponse({"ok": False, "error": f"La serie del equipo que retiras ({vieja}) no coincide con la ONU del servicio. "
                                                       "Revisa la etiqueta del equipo: si es otro, avisa a coordinación"})
        if act["sn"] == sn:
            return JSONResponse({"ok": False, "error": "Esa es la serie de la ONU actual: escanea la nueva"})
        wan_manual = None
        if act.get("pppoe_olt") is False:  # lo de PIMENTEL: sin PPPoE en la OLT, la nueva quedaría sin internet
            sv = fila("SELECT pppuser, ppppass FROM tblservicios WHERE id=:s", s=int(act["servicio_id"])) or {}
            if not (sv.get("pppuser") and sv.get("ppppass")):
                return JSONResponse({"ok": False, "error": "La ONU actual no tiene el PPPoE guardado en la OLT y el servicio tampoco tiene usuario y clave "
                                                           "PPPoE: el reemplazo la dejaría sin internet. Pide a la oficina que lo revise antes de cambiar"})
            if str(form.get("wan_manual") or "") != "1":
                return JSONResponse({"ok": False, "error": "La OLT no tiene el PPPoE de esta ONU: confirma que lo configurarás en la ONU nueva con el "
                                                           "usuario y la clave del servicio"})
            wan_manual = sv["pppuser"]
            wan_sv = sv
        tipo = str(form.get("tipo") or act.get("tipo") or "").strip()
        r_ = olt._post("/api/v1/onu/cambio", {"olt": act["olt_id"], "olt_id": act["olt_id"], "puerto": act["puerto"], "onu_id": act["onu_id"],
                                              "onu": f"{act['puerto']}:{act['onu_id']}", "accion": "reemplazar", "sn": sn, "tipo": tipo})
    except Exception as e:  # noqa: BLE001
        crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden Nº {oid}: reemplazo de ONU por {sn} con ERROR {e}")
        return JSONResponse({"ok": False, "error": str(e)})
    finally:
        _REEMPLAZANDO.pop(oid, None)
    if isinstance(r_, dict) and (r_.get("ok") is False or r_.get("resultado") == "error" or r_.get("error")):
        err = str(r_.get("error") or r_.get("aviso") or "InventaOLT no hizo el reemplazo")
        crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden Nº {oid}: reemplazo de ONU por {sn} rechazado: {err[:200]}")
        return JSONResponse({"ok": False, "error": err})
    aviso = str(r_.get("aviso") or "") if isinstance(r_, dict) else ""
    lugar = f"{act.get('olt') or ''} {act['puerto']}:{act['onu_id']}".strip()
    txt = (f"Equipo reemplazado: {act['sn']} ({act.get('tipo') or '?'}) -> {sn} ({tipo or '?'}) en {lugar}. "
           f"Motivo: {MOTIVOS_CAMBIO[motivo]}" + (f". Nota: {nota}" if nota else "") + (f". Aviso InventaOLT: {aviso}" if aviso else "")
           + (f". PPPoE {wan_manual} a configurar en la ONU nueva (la OLT no lo tenía)" if wan_manual else ""))
    with engine.begin() as c:
        c.execute(text("UPDATE iw_erp_ordenes SET onu_vieja=:v, onu_nueva=:n, tipo_viejo=:tv, tipo_nuevo=:tn, reemplazado=NOW(), "
                       "detalle=CONCAT(COALESCE(detalle,''), :d) WHERE id=:i"),
                  {"v": act["sn"], "n": sn, "tv": str(act.get("tipo") or ""), "tn": tipo, "d": "\n— " + txt, "i": oid})
        c.execute(text("UPDATE tblservicios SET onu_sn=:n WHERE id=:s"), {"n": sn, "s": act["servicio_id"]})
        c.execute(text("DELETE FROM iw_onu_vinculo WHERE sn=:v"), {"v": act["sn"]})
    olt.registrar(sn, act["servicio_id"], "INTERNET", vc._op(request), "api")
    from . import series_uso
    series_uso.instalar(sn, "orden", oid, int(o["cliente_id"] or 0), o.get("nombre") or "", vc._op(request))
    crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden Nº {oid}: {txt}"[:500])
    _al_ticket(oid, vc._op(request), txt)
    if o.get("cambio_estado") == "aprobado":
        avisar_orden(request, oid, "cambio_hecho", txt)
    _gps_onu_orden(request, oid, act["olt_id"], act["puerto"], act["onu_id"], act["servicio_id"])
    if wan_manual:  # Julio 18/12: si el modelo acepta la WAN por CLI, el PPPoE del servicio se envía por la OLT (Modo ONU › Routing PPPoE)
        try:
            vlan = str(act.get("vlan") or act.get("vlan_servicio") or "")
            r2 = olt._post("/api/v1/onu/cambio", {"olt": act["olt_id"], "olt_id": act["olt_id"], "puerto": act["puerto"], "onu_id": act["onu_id"],
                                                  "onu": f"{act['puerto']}:{act['onu_id']}", "accion": "modo", "modo": "routing", "wan": "pppoe",
                                                  "vlan": vlan, "usuario": wan_sv["pppuser"], "clave": wan_sv["ppppass"]}) if vlan else None
        except Exception as e:  # noqa: BLE001
            r2 = {"ok": False, "error": str(e)}
        if isinstance(r2, dict) and r2.get("ok"):
            t2 = f"PPPoE {wan_manual} enviado a la ONU nueva por la OLT"
            crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden Nº {oid}: {t2}")
            _al_ticket(oid, vc._op(request), t2)
            return JSONResponse({"ok": True, "aviso": aviso, "texto": txt.replace(" a configurar en la ONU nueva (la OLT no lo tenía)", "")
                                 + f". {t2}. Espera un minuto y pulsa «Verificar». Luego anota el WiFi nuevo y cierra la orden."})
        err2 = str((r2 or {}).get("error") or "sin VLAN") if isinstance(r2, dict) or r2 is None else ""
        crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden Nº {oid}: no se pudo enviar el PPPoE por la OLT ({err2[:150]}); va a mano")
        return JSONResponse({"ok": True, "wan_manual": True, "aviso": aviso, "texto": txt + " AHORA entra a la página de la ONU nueva y configura la "
                             "conexión PPPoE con el usuario y la clave del servicio; luego pulsa «Verificar», anota el WiFi y cierra la orden."})
    return JSONResponse({"ok": True, "texto": txt + " Espera un minuto y pulsa «Verificar». Luego anota el WiFi nuevo y cierra la orden: eso cierra el ticket.",
                         "aviso": aviso})


# ---------------------------------------------------------------- WiFi del cliente al cerrar (Julio 07/12)
def _wifi_form(form) -> dict:
    w = {k: " ".join(str(form.get(k) or "").split())[:100] for k in ("onu_ssid_wifi", "onu_password_wifi")}
    return {k: v for k, v in w.items() if v}


def _servicio_orden(o) -> int:
    """Servicio del cliente de la orden: el de la ONU nueva/vieja si hubo cambio, si no el anotado en la orden, si no el primero."""
    if not o.get("cliente_id"):
        return 0
    for sn in (o.get("onu_nueva"), o.get("onu_vieja")):
        if sn:
            s = valor("SELECT id FROM tblservicios WHERE idcliente=:c AND onu_sn=:n LIMIT 1", c=int(o["cliente_id"]), n=sn)
            if s:
                return int(s)
    return int(valor("SELECT id FROM tblservicios WHERE idcliente=:c ORDER BY id=:s DESC, id LIMIT 1", c=int(o["cliente_id"]), s=int(o.get("servicio_id") or 0)) or 0)


def wifi_de(o) -> dict:
    sid = _servicio_orden(o)
    return (fila("SELECT id, onu_ssid_wifi, onu_password_wifi FROM tblservicios WHERE id=:i", i=sid) or {}) if sid else {}


def cerradas_hoy(lid: int) -> list[dict]:
    """Órdenes con cliente que el técnico cerró hoy: puede corregir el WiFi hasta las 11:59 PM."""
    tablas()
    pid = personal_de_login(lid)
    if not pid:
        return []
    out = []
    for x in filas(SELECT + "WHERE o.tecnico_id=:p AND o.estado='cerrada' AND o.cliente_id>0 AND DATE(o.cerrado)=CURDATE() ORDER BY o.cerrado DESC", p=pid):
        x = _decorar(x)
        x["wifi"] = wifi_de(x)
        out.append(x)
    return out


@r.post(BASE + "/{oid:int}/wifi")
async def wifi(request: Request, oid: int):
    """Corregir el WiFi del cliente el mismo día en que se cerró la orden; después, solo la oficina."""
    from . import crud
    tablas()
    form = await request.form()
    try:
        o = _mia(request, oid)
        if o["estado"] != "cerrada" or not o["cerrado"] or o["cerrado"].date() != datetime.now().date():
            raise ValueError("El WiFi solo se corrige el mismo día en que se cerró la orden; después, la oficina")
        w = _wifi_form(form)
        sid = _servicio_orden(o)
        if not w or not sid:
            raise ValueError("Escribe el nombre o la clave del WiFi")
        with engine.begin() as c:
            c.execute(text("UPDATE tblservicios SET " + ", ".join(f"{k}=:{k}" for k in w) + " WHERE id=:s"), {**w, "s": sid})
        crud.log(int(o["cliente_id"]), vc._op(request), f"Orden Nº {oid}: WiFi corregido después de cerrar")
        _al_ticket(oid, vc._op(request), "WiFi del cliente corregido por el técnico.")
    except ValueError as e:
        return vc._ir("/erp/tecnico", error=str(e))
    return vc._ir("/erp/tecnico", ok=f"WiFi guardado (orden Nº {oid})")


@r.post(BASE + "/{oid:int}/revertir")
async def revertir(request: Request, oid: int):
    """Volver al equipo anterior el mismo día (Julio 07/12: si se validó mal): reemplaza otra vez, ahora la nueva por la vieja."""
    import time as _t
    from . import crud, olt
    tablas()
    form = await request.form()
    o = None
    try:
        o = _mia(request, oid)
        if not o.get("onu_nueva") or not o.get("onu_vieja") or not o.get("reemplazado"):
            raise ValueError("Esta orden no tiene un cambio de equipo que revertir")
        if o["reemplazado"].date() != datetime.now().date():
            raise ValueError("Solo se puede volver al equipo anterior el mismo día del cambio; después, la oficina en InventaOLT")
        motivo = " ".join(str(form.get("motivo") or "").split())[:300]
        if not motivo:
            raise ValueError("Escribe por qué vuelves al equipo anterior")
        if _t.time() - _REEMPLAZANDO.get(oid, 0) < 120:
            raise ValueError("Ya se está haciendo un cambio en esta orden: espera la respuesta")
        _REEMPLAZANDO[oid] = _t.time()
        try:
            nueva = estado_onu(o["onu_nueva"])
            if not nueva.get("puerto"):
                raise ValueError(f"No encuentro la ONU {o['onu_nueva']} en InventaOLT")
            if nueva.get("pppoe_olt") is False:
                raise ValueError("La ONU actual no tiene el PPPoE guardado en la OLT: pide a la oficina que lo revise antes de volver")
            r_ = olt._post("/api/v1/onu/cambio", {"olt": nueva["olt_id"], "olt_id": nueva["olt_id"], "puerto": nueva["puerto"], "onu_id": nueva["onu_id"],
                                                  "onu": f"{nueva['puerto']}:{nueva['onu_id']}", "accion": "reemplazar", "sn": o["onu_vieja"],
                                                  "tipo": o.get("tipo_viejo") or nueva.get("tipo") or ""})
        finally:
            _REEMPLAZANDO.pop(oid, None)
        if isinstance(r_, dict) and (r_.get("ok") is False or r_.get("resultado") == "error" or r_.get("error")):
            raise ValueError("InventaOLT no hizo el cambio: " + str(r_.get("error") or r_.get("aviso") or ""))
    except (ValueError, ConnectionError, PermissionError) as e:
        crud.log(int(o["cliente_id"] or 0) if o else 0, vc._op(request), f"Orden Nº {oid}: volver al equipo anterior falló: {str(e)[:200]}")
        return vc._ir("/erp/tecnico", error=str(e))
    sid = int(valor("SELECT id FROM tblservicios WHERE idcliente=:c AND onu_sn=:n LIMIT 1", c=int(o["cliente_id"]), n=o["onu_nueva"]) or 0)
    txt = f"Vuelta al equipo anterior: {o['onu_nueva']} -> {o['onu_vieja']} ({o.get('tipo_viejo') or '?'}). Motivo: {motivo}"
    with engine.begin() as c:
        c.execute(text("UPDATE iw_erp_ordenes SET onu_nueva='', onu_vieja='', tipo_nuevo='', reemplazado=NULL, detalle=CONCAT(COALESCE(detalle,''), :d) WHERE id=:i"),
                  {"d": "\n— " + txt, "i": oid})
        if sid:
            c.execute(text("UPDATE tblservicios SET onu_sn=:v WHERE id=:s"), {"v": o["onu_vieja"], "s": sid})
        c.execute(text("DELETE FROM iw_onu_vinculo WHERE sn=:n"), {"n": o["onu_nueva"]})
    if sid:
        olt.registrar(o["onu_vieja"], sid, "INTERNET", vc._op(request), "api")
    from . import series_uso
    series_uso.deshacer(o["onu_nueva"], "orden", oid, vc._op(request), f"Se volvió al equipo anterior: {motivo}"[:150])
    crud.log(int(o["cliente_id"] or 0), vc._op(request), f"Orden Nº {oid}: {txt}"[:500])
    _al_ticket(oid, vc._op(request), txt)
    return vc._ir("/erp/tecnico", ok=f"Orden Nº {oid}: se volvió a la ONU {o['onu_vieja']}. Verifica que conecte.")
