"""RRHH: zonas, equipos de venta y cuadrillas, ruta semanal, asistencia e importación del Excel de trabajadores.

Reemplaza el Excel «Trabajadores.xlsx» que llevaba el área de ventas:
- Personal (crm.py, ficha única por DNI) ahora guarda rol, jefe a cargo, equipo o cuadrilla, jornada y turno.
- Zonas: catálogo de lugares a donde sale la fuerza de venta (Túcume, Pácora, Jayanca…).
- Equipos y cuadrillas: grupos con líder; un equipo de ventas tiene su supervisor, una cuadrilla técnica su líder y vehículo.
- Ruta semanal: por equipo y día, la zona que le toca (hoja «Horarios»: «vans → Túcume, Pácora, Jayanca…»).
- Asistencia: una marca por persona y día (A asistió, F falta, D descanso, T tardanza, P permiso), con quién la marcó
  (hoja «horario general», que solo tenía colores).
- Importar: crea en Personal a los asesores del Excel (nombre + DNI de la hoja VENTAS) y a los ex trabajadores como inactivos.
Vive en el ERP (menú ERP › Equipos y asistencia). Permisos: Ajustes › Gestión de personal › ERP (llaves crm/equipos, crm/zonas, crm/rutas,
crm/asistencia y crm/personal/importar).
"""
import html
import io
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()
BASE = "/erp/equipos"
ROLES = {"admin_erp": "Administrador ERP", "vendedor": "Vendedor", "supervisor": "Supervisor de ventas", "jefe_ventas": "Jefe de ventas", "jefe_planta": "Jefe de planta", "almacenero": "Almacenero", "tecnico": "Técnico",
         "lider_cuadrilla": "Líder de cuadrilla", "coordinador": "Coordinación / validación", "administrativo": "Administrativo", "rrhh": "Recursos humanos", "otro": "Otro"}
JORNADAS = ["Part time", "Full time"]
TURNOS = ["Mañana", "Tarde", "Completo"]
TIPOS_GRUPO = {"ventas": "Equipo de ventas", "cuadrilla": "Cuadrilla técnica"}
# marcas de asistencia: (texto, color de fondo)
MARCAS = {"A": ("Asistió", "#00acac"), "F": ("Falta", "#ff5b57"), "D": ("Descanso", "#8a96a3"), "T": ("Tardanza", "#f59c1a"), "P": ("Permiso", "#727cb6"), "V": ("Vacaciones", "#348fe2"),
          "Fe": ("Feriado / no laborable", "#9b6fd0"), "DM": ("Descanso médico", "#2d9cdb"), "L": ("Licencia", "#5b6b82")}
# domingos y feriados del calendario: sin marca cuentan como «Fe» (no laborable, no es falta ni descuenta)


def _pascua(anio: int) -> date:
    a, b, c = anio % 19, anio // 100, anio % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * l_) // 433
    mes = (h + l_ - 7 * m + 90) // 25
    return date(anio, mes, (h + l_ - 7 * m + 33 * mes + 19) % 32)


def feriados_peru(anio: int) -> list[tuple[date, str]]:
    """Feriados nacionales de Perú (Ley 31788 y anteriores: 16 días). Los días no laborables por decreto se agregan a mano."""
    p = _pascua(anio)
    fijos = [(1, 1, "Año Nuevo"), (5, 1, "Día del Trabajo"), (6, 7, "Batalla de Arica y Día de la Bandera"), (6, 29, "San Pedro y San Pablo"),
             (7, 23, "Día de la Fuerza Aérea del Perú"), (7, 28, "Fiestas Patrias"), (7, 29, "Fiestas Patrias"), (8, 6, "Batalla de Junín"),
             (8, 30, "Santa Rosa de Lima"), (10, 8, "Combate de Angamos"), (11, 1, "Día de Todos los Santos"), (12, 8, "Inmaculada Concepción"),
             (12, 9, "Batalla de Ayacucho"), (12, 25, "Navidad")]
    out = [(date(anio, m, d), n) for m, d, n in fijos] + [(p - timedelta(days=3), "Jueves Santo"), (p - timedelta(days=2), "Viernes Santo")]
    return sorted(out)


def cargar_feriados(anio: int, conn=None) -> int:
    sql = text("INSERT IGNORE INTO iw_rrhh_feriados (fecha, nombre) VALUES (:f, :n)")
    if conn is not None:
        return sum(conn.execute(sql, {"f": f, "n": n}).rowcount for f, n in feriados_peru(anio))
    with engine.begin() as c:
        return sum(c.execute(sql, {"f": f, "n": n}).rowcount for f, n in feriados_peru(anio))


def feriados_rango(ini: date, fin: date) -> dict:
    return {x["fecha"]: x["nombre"] for x in filas("SELECT fecha, nombre FROM iw_rrhh_feriados WHERE fecha BETWEEN :d AND :h", d=ini, h=fin)}
_CLAVES = {k.upper(): k for k in MARCAS}
DIAS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
_LISTO = False


def tablas():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_zonas (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(80) NOT NULL, "
                       "referencia VARCHAR(255) NOT NULL DEFAULT '', activo TINYINT NOT NULL DEFAULT 1, creado DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY u (nombre))"))
        # zona dibujada (Google Earth / My Maps → KML): polígono [[lat, lng], …] y color para el mapa
        c.execute(text("ALTER TABLE iw_rrhh_zonas ADD COLUMN IF NOT EXISTS poligono MEDIUMTEXT NULL"))
        c.execute(text("ALTER TABLE iw_rrhh_zonas ADD COLUMN IF NOT EXISTS color VARCHAR(9) NOT NULL DEFAULT ''"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_grupos (id INT AUTO_INCREMENT PRIMARY KEY, tipo VARCHAR(10) NOT NULL DEFAULT 'ventas', "
                       "nombre VARCHAR(80) NOT NULL, lider_id INT NULL, vehiculo_id INT NULL, nota VARCHAR(255) NOT NULL DEFAULT '', "
                       "activo TINYINT NOT NULL DEFAULT 1, creado DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY u (tipo, nombre))"))
        # equipos de apoyo: además de su equipo principal (grupo_id) la persona sale en la ruta y lista de estos;
        # asistencia, jefe, ventas y metas siguen solo en el principal
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_apoyo (personal_id INT NOT NULL, grupo_id INT NOT NULL, PRIMARY KEY (personal_id, grupo_id))"))
        # Julio 17/12: jefes de apoyo (p. ej. un técnico que trabaja para planta interna e instalaciones tiene 2 jefes):
        # el jefe de apoyo también lo ve a su cargo (órdenes, técnicos, ventas de su equipo y su ficha)
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_jefe_apoyo (personal_id INT NOT NULL, jefe_id INT NOT NULL, PRIMARY KEY (personal_id, jefe_id), KEY j (jefe_id))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_rutas (id INT AUTO_INCREMENT PRIMARY KEY, grupo_id INT NOT NULL, fecha DATE NOT NULL, "
                       "zona_id INT NULL, nota VARCHAR(160) NOT NULL DEFAULT '', actualizado DATETIME NULL, actualizado_por INT NOT NULL DEFAULT 0, "
                       "UNIQUE KEY u (grupo_id, fecha), KEY f (fecha))"))
        # varias zonas por día (ids separados por coma); zona_id queda con la primera
        c.execute(text("ALTER TABLE iw_rrhh_rutas ADD COLUMN IF NOT EXISTS zonas VARCHAR(500) NOT NULL DEFAULT ''"))
        c.execute(text("UPDATE iw_rrhh_rutas SET zonas=CAST(zona_id AS CHAR) WHERE zonas='' AND zona_id IS NOT NULL"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_asistencia (id INT AUTO_INCREMENT PRIMARY KEY, personal_id INT NOT NULL, fecha DATE NOT NULL, "
                       "marca CHAR(1) NOT NULL, nota VARCHAR(160) NOT NULL DEFAULT '', marcado DATETIME NULL, marcado_por INT NOT NULL DEFAULT 0, "
                       "UNIQUE KEY u (personal_id, fecha), KEY f (fecha))"))
        c.execute(text("ALTER TABLE iw_rrhh_asistencia MODIFY marca VARCHAR(2) NOT NULL"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_feriados (fecha DATE PRIMARY KEY, nombre VARCHAR(100) NOT NULL DEFAULT '')"))
        if not c.execute(text("SELECT COUNT(*) FROM iw_rrhh_feriados")).scalar():  # primera vez: feriados nacionales de este año y el siguiente
            for a_ in (date.today().year, date.today().year + 1):
                cargar_feriados(a_, c)
    _LISTO = True
    from . import crm
    crm.tablas()


# ---------------------------------------------------------------- utilidades
def _pagina(request, nombre, **ctx):
    from .main import pagina
    tablas()
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


def _op(request) -> int:
    return int(request.state.op["id"])


def _puede(request, permiso: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, "crm/" + permiso)


def _pestanas():
    return [("equipos", BASE, "Equipos y cuadrillas"), ("zonas", BASE + "/zonas", "Zonas"),
            ("rutas", BASE + "/rutas", "Ruta semanal"), ("asistencia", BASE + "/asistencia", "Asistencia")]


def _lunes(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _fecha(s: str, defecto: date) -> date:
    try:
        return date.fromisoformat((s or "")[:10])
    except ValueError:
        return defecto


def _personal_activo():
    return filas("SELECT id, nombre, rol FROM iw_crm_personal WHERE interno=0 AND activo=1 ORDER BY nombre")


# ================================================================ ZONAS
_CAMPOS_ZONA = [Campo("nombre", "Nombre de la zona", requerido=True, placeholder="Túcume"),
                Campo("referencia", "Referencia", placeholder="Distrito, sector o centro poblado"),
                Campo("activo", "Estado", "select", [("1", "Activa"), ("0", "Inactiva")])]


@r.get(BASE + "/zonas")
def zonas(request: Request):
    tablas()
    usos = defaultdict(int)
    for x in filas("SELECT zonas FROM iw_rrhh_rutas WHERE zonas<>''"):
        for z in x["zonas"].split(","):
            if z.isdigit():
                usos[int(z)] += 1
    fs = filas("SELECT * FROM iw_rrhh_zonas ORDER BY activo DESC, nombre")
    for x in fs:
        x["estado"], x["estado_color"] = ("Activa", "#00acac") if x["activo"] else ("Inactiva", "#8a96a3")
        x["dias"] = usos.get(int(x["id"]), 0)
    puede_ed = _puede(request, "zonas/editar")
    mapa = [{"id": int(x["id"]), "n": x["nombre"], "c": x["color"] or _COLORES[i % len(_COLORES)], "p": json.loads(x["poligono"]), "a": int(x["activo"])}
            for i, x in enumerate(fs) if x.get("poligono")]
    for x in fs:
        x["mapa"] = "Sí" if x.get("poligono") else ""
        # Julio 19/12: botón Ubicar, centra el mapa de arriba en la zona
        x["ubicar"] = (f'<a href="#zonas-mapa" onclick="iwUbicar({int(x["id"])});return false" title="Ubicar en el mapa" '
                       f'style="white-space:nowrap"><i class="fa-solid fa-location-crosshairs"></i> Ubicar</a>') if x.get("poligono") else ""
    from .main import plantillas
    arriba = plantillas.get_template("_zonas_mapa.html").render(mapa=mapa, puede=puede_ed, base=BASE)
    return _pagina(request, "lista.html", titulo="Zonas", encabezado="Equipos, rutas y asistencia", miga="ERP / Zonas", pestanas=_pestanas(), pestana="zonas", arriba=arriba,
                   columnas=[("nombre", "Zona", "link"), ("referencia", "Referencia", ""), ("mapa", "En el mapa", ""), ("dias", "Días programados", "num"), ("estado", "Estado", "lbl"), ("ubicar", "", "html")],
                   filas=fs, pk="id", url_nuevo=BASE + "/zonas/nuevo" if _puede(request, "zonas/editar") else "",
                   url_editar=BASE + "/zonas/{id}" if _puede(request, "zonas/editar") else "",
                   nota="Lugares a donde salen los equipos de venta. Se usan en la Ruta semanal.")


_COLORES = ["#348fe2", "#00acac", "#f59c1a", "#ff5b57", "#727cb6", "#32a932", "#e83e8c", "#8a6d3b", "#17a2b8", "#6f42c1"]


def leer_kml(datos: bytes) -> list[dict]:
    """Polígonos de un KML o KMZ (Google Earth / My Maps): [{nombre, poligono [[lat, lng]…]}]."""
    import io
    import xml.etree.ElementTree as ET
    import zipfile
    if datos[:2] == b"PK":  # KMZ = zip con doc.kml
        with zipfile.ZipFile(io.BytesIO(datos)) as z:
            kml = next((n for n in z.namelist() if n.lower().endswith(".kml")), None)
            if not kml:
                raise ValueError("El KMZ no trae ningún .kml")
            datos = z.read(kml)
    if b"<!ENTITY" in datos or b"<!DOCTYPE" in datos:
        raise ValueError("Archivo KML no válido")
    try:
        raiz = ET.fromstring(datos)
    except ET.ParseError:
        raise ValueError("No se pudo leer el archivo: ¿es un KML o KMZ?") from None
    salida = []
    for pm in raiz.iter():
        if not pm.tag.endswith("Placemark"):
            continue
        nombre = next((e.text or "" for e in pm if e.tag.endswith("}name")), "").strip()
        for pol in (e for e in pm.iter() if e.tag.endswith("}Polygon")):
            ext = next((e for e in pol.iter() if e.tag.endswith("}outerBoundaryIs")), pol)
            coords = next((e.text for e in ext.iter() if e.tag.endswith("}coordinates")), "") or ""
            pts = []
            for t in coords.split():
                partes = t.split(",")
                try:
                    lng, lat = float(partes[0]), float(partes[1])
                except (ValueError, IndexError):
                    continue
                pts.append([round(lat, 6), round(lng, 6)])
            if len(pts) >= 3 and nombre:
                salida.append({"nombre": nombre, "poligono": pts})
                break
    return salida


def _nombre_zona(n: str) -> str:
    """«FTTH PIMENTEL LOMAS» → «Pimentel Lomas» (quita el prefijo FTTH / FTHH)."""
    n = re.sub(r"^\s*FT[TH]H\s*-?\s*", "", n, flags=re.I)
    return " ".join(n.split()).title()[:80] or n[:80]


@r.get(BASE + "/zonas/importar")
def zonas_importar_form(request: Request):
    return _pagina(request, "form.html", titulo="Importar zonas desde Google Earth (KML)", volver=BASE + "/zonas", boton="Importar",
                   grupos=[("", [Campo("archivo", "Archivo KML o KMZ", "archivo", requerido=True, placeholder=".kml,.kmz")])], valores={},
                   nota="Cada polígono del archivo queda como una zona con su dibujo en el mapa. El nombre se toma del polígono, sin el «FTTH» del "
                        "inicio. Si la zona ya existe con ese nombre, solo se actualiza su dibujo.")


@r.post(BASE + "/zonas/importar")
async def zonas_importar(request: Request):
    tablas()
    f = await request.form()
    arch = f.get("archivo")
    try:
        if not arch or not getattr(arch, "filename", ""):
            raise ValueError("Elige el archivo KML o KMZ")
        datos = await arch.read()
        if len(datos) > 8 * 1024 * 1024:
            raise ValueError("El archivo pesa más de 8 MB")
        pols = leer_kml(datos)
        if not pols:
            raise ValueError("El archivo no tiene polígonos (zonas dibujadas)")
    except ValueError as e:
        return _ir(BASE + "/zonas/importar", error=str(e))
    nuevas = act = 0
    with engine.begin() as c:
        for i, z in enumerate(pols):
            nom = _nombre_zona(z["nombre"])
            pj = json.dumps(z["poligono"], separators=(",", ":"))
            zid = c.execute(text("SELECT id FROM iw_rrhh_zonas WHERE nombre=:n"), {"n": nom}).scalar()
            if zid:
                c.execute(text("UPDATE iw_rrhh_zonas SET poligono=:p WHERE id=:i"), {"p": pj, "i": zid}); act += 1
            else:
                c.execute(text("INSERT INTO iw_rrhh_zonas (nombre, referencia, activo, poligono, color) VALUES (:n, :r, 1, :p, :c)"),
                          {"n": nom, "r": z["nombre"][:255], "p": pj, "c": _COLORES[i % len(_COLORES)]}); nuevas += 1
    crud.log(0, _op(request), f"ERP Zonas: importadas desde KML ({nuevas} nuevas, {act} actualizadas)")
    return _ir(BASE + "/zonas", ok=f"Zonas importadas: {nuevas} nuevas, {act} actualizadas")


@r.get(BASE + "/zonas/nuevo")
@r.get(BASE + "/zonas/{zid:int}")
def zona_form(request: Request, zid: int = 0):
    tablas()
    v = fila("SELECT * FROM iw_rrhh_zonas WHERE id=:i", i=zid) if zid else {"activo": 1}
    if v:
        v["activo"] = str(int(v.get("activo") or 0))
    return _pagina(request, "form.html", titulo="Editar zona" if zid else "Nueva zona", grupos=[("", _CAMPOS_ZONA)], valores=v, volver=BASE + "/zonas")


@r.post(BASE + "/zonas/nuevo")
@r.post(BASE + "/zonas/{zid:int}")
async def zona_guardar(request: Request, zid: int = 0):
    tablas()
    try:
        d = crud.valores_form(_CAMPOS_ZONA, await request.form())
        d["nombre"] = " ".join(d["nombre"].split())[:80]
        d["referencia"] = " ".join(d.get("referencia", "").split())[:255]
        d["activo"] = 1 if d.get("activo") == "1" else 0
        if valor("SELECT COUNT(*) FROM iw_rrhh_zonas WHERE nombre=:n AND id<>:i", n=d["nombre"], i=zid):
            raise ValueError(f"La zona «{d['nombre']}» ya existe")
        crud.guardar("iw_rrhh_zonas", "id", zid, d)
    except ValueError as e:
        return _ir(f"{BASE}/zonas/{zid or 'nuevo'}", error=str(e))
    return _ir(BASE + "/zonas", ok="Zona guardada")


# ================================================================ EQUIPOS Y CUADRILLAS
def apoyo_de(pid: int) -> str:
    tablas()
    return ",".join(str(int(x["grupo_id"])) for x in filas("SELECT grupo_id FROM iw_rrhh_apoyo WHERE personal_id=:p ORDER BY grupo_id", p=pid))


def guardar_apoyo(pid: int, valor_txt: str, principal):
    tablas()
    ids = {int(x) for x in str(valor_txt or "").split(",") if x.strip().isdigit()} - {int(principal or 0)}
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_rrhh_apoyo WHERE personal_id=:p"), {"p": pid})
        for g in ids:
            c.execute(text("INSERT INTO iw_rrhh_apoyo (personal_id, grupo_id) VALUES (:p, :g)"), {"p": pid, "g": g})


def jefes_apoyo_de(pid: int) -> str:
    tablas()
    return ",".join(str(int(x["jefe_id"])) for x in filas("SELECT jefe_id FROM iw_rrhh_jefe_apoyo WHERE personal_id=:p ORDER BY jefe_id", p=pid))


def guardar_jefes_apoyo(pid: int, valor_txt: str, principal):
    tablas()
    ids = {int(x) for x in str(valor_txt or "").split(",") if x.strip().isdigit()} - {int(principal or 0), int(pid)}
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_rrhh_jefe_apoyo WHERE personal_id=:p"), {"p": pid})
        for j in ids:
            c.execute(text("INSERT INTO iw_rrhh_jefe_apoyo (personal_id, jefe_id) VALUES (:p, :j)"), {"p": pid, "j": j})


def jefes_apoyo() -> dict:
    """{personal_id: {jefe_id, ...}} de todos los jefes de apoyo."""
    tablas()
    out = {}
    for x in filas("SELECT personal_id, jefe_id FROM iw_rrhh_jefe_apoyo"):
        out.setdefault(int(x["personal_id"]), set()).add(int(x["jefe_id"]))
    return out


A_CARGO_SQL = "(p.jefe_id=:j OR p.id IN (SELECT personal_id FROM iw_rrhh_jefe_apoyo WHERE jefe_id=:j))"


def _apoyos():
    """{grupo_id: [nombres]} de quienes apoyan a cada equipo (personal activo)."""
    d = defaultdict(list)
    for x in filas("SELECT a.grupo_id, p.nombre FROM iw_rrhh_apoyo a JOIN iw_crm_personal p ON p.id=a.personal_id "
                   "WHERE p.interno=0 AND p.activo=1 ORDER BY p.nombre"):
        d[int(x["grupo_id"])].append(x["nombre"])
    return d


def _es_admin(request) -> bool:
    from . import acceso, ventas_campo as vc
    op = request.state.op or {}
    if acceso.es_libre(op) or int(op.get("id") or 0) == 1 or acceso.puede_permiso(op, "crm/campo/admin"):
        return True
    me = vc.yo(request)
    return bool(me and me.get("rol") == "admin_erp")


def _alcance(request):
    """Alcance en Equipos y Asistencia (Julio 12/12): admin ve todo (None); supervisor, jefe de ventas y jefe de planta
    su gente ((rama, login)); el resto (operadores de MikroWISP, oficina) solo el personal que no está en ningún grupo."""
    from . import crm
    a = crm._alcance_personal(request) if request is not None else None
    if request is not None and crm.es_rrhh(request):
        return None
    if a is None and request is not None and not _es_admin(request):
        return "sin_grupo"
    return a


def _solo_cuadrillas(request) -> bool:
    """El jefe de planta arma cuadrillas técnicas, no equipos de ventas."""
    from . import ventas_campo as vc
    if _es_admin(request):
        return False
    me = vc.yo(request)
    rol = (me or {}).get("rol") or valor("SELECT perfil FROM iw_erp_acceso WHERE login_id=:i", i=_op(request)) or ""
    return rol == "jefe_planta"


def _rama_mando(request):
    """None = puede con todos los equipos (admin, jefe sin ficha…). Si no, ids de su rama: un supervisor o jefe
    solo crea y edita equipos cuyo líder es él o alguien de su gente. Oficina (sin_grupo): ningún equipo."""
    a = _alcance(request)
    if a == "sin_grupo":
        return set()
    return None if a is None or not a[0] else set(int(i) for i in a[0])


def _campos_grupo(rama=None, solo_cuadrillas=False):
    veh = []
    try:
        veh = filas("SELECT id, placa, marca, modelo FROM iw_car_vehiculos ORDER BY placa")
    except Exception:  # noqa: BLE001 - el módulo Carros puede no tener tablas aún
        pass
    tipos = [("cuadrilla", TIPOS_GRUPO["cuadrilla"])] if solo_cuadrillas else list(TIPOS_GRUPO.items())
    return [Campo("tipo", "Tipo", "select", tipos, requerido=True),
            Campo("nombre", "Nombre", requerido=True, placeholder="Vans, Equipo Alejandro, Cuadrilla 1…"),
            Campo("lider_id", "Supervisor o líder", "select", ([] if rama is not None else [("", "— Sin líder —")]) + [
                (str(x["id"]), x["nombre"] + (f" ({ROLES.get(x['rol'], '')})" if x["rol"] else "")) for x in _personal_activo()
                if rama is None or int(x["id"]) in rama], requerido=rama is not None),
            Campo("vehiculo_id", "Vehículo (Carros)", "select", [("", "— Ninguno —")] + [(str(x["id"]), f"{x['placa']} · {x['marca']} {x['modelo']}") for x in veh]),
            Campo("nota", "Nota"),
            Campo("activo", "Estado", "select", [("1", "Activo"), ("0", "Inactivo")])]


@r.get(BASE)
def equipos(request: Request):
    # quien no tiene «Equipos» pero sí Asistencia, Ruta semanal o Zonas entra directo a esa pestaña (el menú lleva aquí)
    if not _puede(request, "equipos/menu"):
        for perm, url in (("asistencia/menu", "/asistencia"), ("rutas/menu", "/rutas"), ("zonas/menu", "/zonas")):
            if _puede(request, perm):
                return RedirectResponse(BASE + url, status_code=303)
    tablas()
    integ = defaultdict(list)
    for x in filas("SELECT id, nombre, grupo_id, rol FROM iw_crm_personal WHERE interno=0 AND activo=1 AND grupo_id IS NOT NULL ORDER BY nombre"):
        integ[int(x["grupo_id"])].append(x)
    fs = filas("SELECT g.*, p.nombre lider, v.placa FROM iw_rrhh_grupos g LEFT JOIN iw_crm_personal p ON p.id=g.lider_id "
               "LEFT JOIN iw_car_vehiculos v ON v.id=g.vehiculo_id ORDER BY g.activo DESC, g.tipo DESC, g.nombre") if _hay_carros() else filas(
        "SELECT g.*, p.nombre lider, NULL placa FROM iw_rrhh_grupos g LEFT JOIN iw_crm_personal p ON p.id=g.lider_id ORDER BY g.activo DESC, g.tipo DESC, g.nombre")
    if _rama_mando(request) is not None:  # supervisor o jefe: solo los equipos de su gente
        vis = {int(x["id"]) for x in _grupos_visibles(request, activos=False)}
        fs = [g for g in fs if int(g["id"]) in vis]
    apoyos = _apoyos()
    for x in fs:
        x["tipo_txt"] = TIPOS_GRUPO.get(x["tipo"], x["tipo"])
        x["tipo_txt_color"] = "#348fe2" if x["tipo"] == "ventas" else "#727cb6"
        gente = integ.get(int(x["id"]), [])
        apo = apoyos.get(int(x["id"]), [])
        x["n"] = len(gente) + len(apo)
        x["integrantes"] = (", ".join([html.escape(p["nombre"].title()) for p in gente]
                                      + [f'{html.escape(n.title())} <small style="color:#b86e00">(apoyo)</small>' for n in apo])
                            or '<span style="color:#6b7785">Sin integrantes (se asignan en la ficha de Personal)</span>')
        x["estado"], x["estado_color"] = ("Activo", "#00acac") if x["activo"] else ("Inactivo", "#8a96a3")
    puede = _puede(request, "equipos/editar") and _alcance(request) != "sin_grupo"
    cond, p = ["p.interno=0", "p.activo=1", "p.grupo_id IS NULL"], {}
    _filtro_alcance(request, cond, p)
    sueltos = filas(f"SELECT p.nombre, p.rol FROM iw_crm_personal p WHERE {' AND '.join(cond)} ORDER BY p.nombre", **p)
    arriba = ('<div class="panel" style="margin-bottom:12px"><div class="panel-cab" style="background:#f5f7fa;color:#333">'
              f'Sin equipo ni cuadrilla ({len(sueltos)})</div><div class="panel-cuerpo" style="font-size:12.5px">'
              + (", ".join(f'{html.escape(x["nombre"].title())} <small style="color:#6b7785">({html.escape(ROLES.get(x["rol"] or "", "sin rol"))})</small>'
                           for x in sueltos) or '<span style="color:#6b7785">Todos tienen equipo o cuadrilla.</span>') + '</div></div>')
    return _pagina(request, "lista.html", titulo="Equipos y cuadrillas", arriba=arriba, encabezado="Equipos, rutas y asistencia", miga="ERP / Equipos y cuadrillas", pestanas=_pestanas(),
                   pestana="equipos", filas=fs, pk="id", modal_tam="md",
                   columnas=[("nombre", "Nombre", "link"), ("tipo_txt", "Tipo", "lbl"), ("lider", "Supervisor o líder", ""), ("placa", "Vehículo", ""),
                             ("n", "Integrantes", "num"), ("integrantes", "Quiénes", "html"), ("estado", "Estado", "lbl")],
                   url_nuevo=BASE + "/nuevo" if puede else "", url_editar=BASE + "/{id}" if puede else "",
                   nota="Los integrantes se asignan en <a href=\"/erp/personal\">Personal</a> (campo «Equipo de ventas o cuadrilla»). "
                        "Los equipos de venta salen en la Ruta semanal.")


def _hay_carros() -> bool:
    return bool(valor("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='iw_car_vehiculos'"))


@r.get(BASE + "/nuevo")
@r.get(BASE + "/{gid:int}")
def equipo_form(request: Request, gid: int = 0):
    tablas()
    rama, cuad = _rama_mando(request), _solo_cuadrillas(request)
    if _alcance(request) == "sin_grupo":
        return _ir(BASE, error="Los equipos y cuadrillas los arman el administrador, los supervisores y el jefe de planta")
    v = fila("SELECT * FROM iw_rrhh_grupos WHERE id=:i", i=gid) if gid else {"activo": 1, "tipo": "cuadrilla" if cuad else "ventas"}
    if v and gid and rama is not None and int(v.get("lider_id") or 0) not in rama:
        return _ir(BASE, error="Solo puedes editar los equipos que lideras tú o tu gente")
    if v and gid and cuad and v.get("tipo") != "cuadrilla":
        return _ir(BASE, error="El jefe de planta solo edita cuadrillas")
    if v:
        v["activo"] = str(int(v.get("activo") or 0))
        for k in ("lider_id", "vehiculo_id"):
            v[k] = str(v[k]) if v.get(k) else ""
    return _pagina(request, "form.html", titulo="Editar equipo o cuadrilla" if gid else "Nuevo equipo o cuadrilla", grupos=[("", _campos_grupo(rama, cuad))],
                   valores=v, volver=BASE)


@r.post(BASE + "/nuevo")
@r.post(BASE + "/{gid:int}")
async def equipo_guardar(request: Request, gid: int = 0):
    tablas()
    rama, cuad = _rama_mando(request), _solo_cuadrillas(request)
    try:
        if _alcance(request) == "sin_grupo":
            raise ValueError("Los equipos y cuadrillas los arman el administrador, los supervisores y el jefe de planta")
        if gid and rama is not None and int(valor("SELECT lider_id FROM iw_rrhh_grupos WHERE id=:i", i=gid) or 0) not in rama:
            raise ValueError("Solo puedes editar los equipos que lideras tú o tu gente")
        if gid and cuad and valor("SELECT tipo FROM iw_rrhh_grupos WHERE id=:i", i=gid) != "cuadrilla":
            raise ValueError("El jefe de planta solo edita cuadrillas")
        d = crud.valores_form(_campos_grupo(rama, cuad), await request.form())
        if d["tipo"] not in TIPOS_GRUPO or (cuad and d["tipo"] != "cuadrilla"):
            raise ValueError("Elige el tipo")
        d["nombre"] = " ".join(d["nombre"].split())[:80]
        d["nota"] = " ".join(d.get("nota", "").split())[:255]
        d["activo"] = 1 if d.get("activo") == "1" else 0
        for k in ("lider_id", "vehiculo_id"):
            d[k] = int(d[k]) if str(d.get(k) or "").isdigit() else None
        if rama is not None and d["lider_id"] not in rama:
            raise ValueError("El líder debe ser tú o alguien de tu gente")
        if valor("SELECT COUNT(*) FROM iw_rrhh_grupos WHERE tipo=:t AND nombre=:n AND id<>:i", t=d["tipo"], n=d["nombre"], i=gid):
            raise ValueError(f"Ya existe «{d['nombre']}»")
        gid = crud.guardar("iw_rrhh_grupos", "id", gid, d)
        if d["lider_id"]:  # el líder pertenece a su propio grupo
            with engine.begin() as c:
                c.execute(text("UPDATE iw_crm_personal SET grupo_id=:g WHERE id=:p AND grupo_id IS NULL"), {"g": gid, "p": d["lider_id"]})
    except ValueError as e:
        return _ir(f"{BASE}/{gid or 'nuevo'}", error=str(e))
    return _ir(BASE, ok="Equipo guardado")


# ================================================================ RUTA SEMANAL
@r.get(BASE + "/rutas")
def rutas(request: Request, semana: str = ""):
    tablas()
    ini = _lunes(_fecha(semana, date.today()))
    dias = [ini + timedelta(days=i) for i in range(7)]
    vis = {int(x["id"]) for x in _grupos_visibles(request)}
    grupos = [g for g in filas("SELECT g.id, g.nombre, p.nombre lider FROM iw_rrhh_grupos g LEFT JOIN iw_crm_personal p ON p.id=g.lider_id "
                               "WHERE g.activo=1 AND g.tipo='ventas' ORDER BY g.nombre") if int(g["id"]) in vis]
    gente = defaultdict(list)
    for x in filas("SELECT nombre, grupo_id FROM iw_crm_personal WHERE interno=0 AND activo=1 AND grupo_id IS NOT NULL ORDER BY nombre"):
        gente[int(x["grupo_id"])].append(x["nombre"].title())
    hechas = {(int(x["grupo_id"]), x["fecha"]): x for x in filas(
        "SELECT grupo_id, fecha, zona_id, zonas, nota FROM iw_rrhh_rutas WHERE fecha BETWEEN :d AND :h", d=dias[0], h=dias[-1])}
    for x in hechas.values():
        x["zl"] = [int(z) for z in (x["zonas"] or "").split(",") if z.isdigit()]
    zonas = filas("SELECT id, nombre FROM iw_rrhh_zonas WHERE activo=1 ORDER BY nombre")
    visitas = ultimas_visitas()
    hoy = date.today()
    # Julio 19/12: si la zona ya tiene una visita programada (hoy en adelante), «se visitará en N días» en azul
    prox = {}
    for x in filas("SELECT r.fecha, r.zonas, g.nombre equipo FROM iw_rrhh_rutas r LEFT JOIN iw_rrhh_grupos g ON g.id=r.grupo_id "
                   "WHERE r.fecha>=:h AND r.zonas<>'' ORDER BY r.fecha", h=hoy):
        for zid in [int(z) for z in (x["zonas"] or "").split(",") if z.isdigit()]:
            prox.setdefault(zid, x)
    for z in zonas:
        u = visitas.get(int(z["id"]))
        z["dias_vis"] = (hoy - u["fecha"]).days if u else None
        z["semaforo"], z["emoji"] = semaforo(z["dias_vis"])
        z["ultima"] = f"Última visita: {u['fecha']:%d/%m} ({u['equipo']})" if u else "Nunca visitada"
        p = prox.get(int(z["id"]))
        z["dias_prox"] = (p["fecha"] - hoy).days if p else None
        if p:
            z["ultima"] += f" · Programada: {p['fecha']:%d/%m} ({p['equipo'] or 'equipo'})"
    # orden de la tarjeta (Julio 19/12): nunca visitadas sin programar, próximas (programadas, la más cercana primero) y visitadas
    nunca = [z for z in zonas if z["dias_vis"] is None and z["dias_prox"] is None]
    proximas = sorted([z for z in zonas if z["dias_prox"] is not None], key=lambda z: (z["dias_prox"], z["nombre"]))
    visitadas = sorted([z for z in zonas if z["dias_vis"] is not None and z["dias_prox"] is None], key=lambda z: -z["dias_vis"])
    zonas_orden = [("Nunca visitadas", nunca), ("Próximas", proximas), ("Visitadas", visitadas)]
    apoyos = _apoyos()
    for g in grupos:
        g["gente"] = gente.get(int(g["id"]), []) + [n.title() + " (apoyo)" for n in apoyos.get(int(g["id"]), [])]
        g["dias"] = [hechas.get((int(g["id"]), d)) or {} for d in dias]
    return _pagina(request, "rrhh_rutas.html", pestanas=_pestanas(), pestana="rutas", ini=ini, dias=dias, nombres_dias=DIAS, grupos=grupos,
                   zonas=zonas, zonas_orden=zonas_orden, ant=ini - timedelta(days=7), sig=ini + timedelta(days=7), base=BASE, puede=_puede(request, "rutas/editar"),
                   hoy=date.today())


def ultimas_visitas() -> dict:
    """{zona_id: {fecha, equipo}}: el último día (hasta hoy) en que la zona estuvo en la ruta de algún equipo."""
    tablas()
    u = {}
    for x in filas("SELECT r.fecha, r.zonas, g.nombre equipo FROM iw_rrhh_rutas r LEFT JOIN iw_rrhh_grupos g ON g.id=r.grupo_id "
                   "WHERE r.zonas<>'' AND r.fecha<=CURDATE() ORDER BY r.fecha"):
        for z in x["zonas"].split(","):
            if z.isdigit():
                u[int(z)] = {"fecha": x["fecha"], "equipo": x["equipo"] or "—"}
    return u


def semaforo(dias) -> tuple[str, str]:
    """Verde: más de 7 días sin visita (o nunca); amarillo: de 4 a 7; rojo: 3 días o menos."""
    if dias is None or dias > 7:
        return "#00acac", "🟢"
    if dias >= 4:
        return "#f59c1a", "🟡"
    return "#ff5b57", "🔴"


@r.post(BASE + "/rutas")
async def rutas_guardar(request: Request):
    tablas()
    f = await request.form()
    ini = _lunes(_fecha(f.get("semana", ""), date.today()))
    zonas = {int(x["id"]) for x in filas("SELECT id FROM iw_rrhh_zonas")}
    grupos = {int(x["id"]) for x in filas("SELECT id FROM iw_rrhh_grupos WHERE tipo='ventas'")} & {int(x["id"]) for x in _grupos_visibles(request)}
    n = 0
    with engine.begin() as c:
        for k in list(f.keys()):
            # cada celda equipo×día siempre manda su nota (n_); las zonas (z_) pueden venir varias o ninguna
            m = re.fullmatch(r"n_(\d+)_(\d)", k)
            if not m or int(m[1]) not in grupos:
                continue
            gid, dia = int(m[1]), ini + timedelta(days=int(m[2]))
            zl = []
            for v in f.getlist(f"z_{m[1]}_{m[2]}"):
                if str(v).isdigit() and int(v) in zonas and int(v) not in zl:
                    zl.append(int(v))
            nota = " ".join((f.get(k) or "").split())[:160]
            if not zl and not nota:
                c.execute(text("DELETE FROM iw_rrhh_rutas WHERE grupo_id=:g AND fecha=:f"), {"g": gid, "f": dia})
                continue
            c.execute(text("INSERT INTO iw_rrhh_rutas (grupo_id, fecha, zona_id, zonas, nota, actualizado, actualizado_por) VALUES (:g, :f, :z, :zs, :n, NOW(), :o) "
                           "ON DUPLICATE KEY UPDATE zona_id=VALUES(zona_id), zonas=VALUES(zonas), nota=VALUES(nota), actualizado=NOW(), actualizado_por=VALUES(actualizado_por)"),
                      {"g": gid, "f": dia, "z": zl[0] if zl else None, "zs": ",".join(map(str, zl))[:500], "n": nota, "o": _op(request)})
            n += 1 if zl else 0
    return _ir(f"{BASE}/rutas?semana={ini}", ok=f"Ruta de la semana guardada ({n} días con zona)")


@r.post(BASE + "/rutas/copiar")
async def rutas_copiar(request: Request):
    """Copia la ruta de la semana anterior en la semana mostrada (solo los días que aún no tienen zona)."""
    tablas()
    ini = _lunes(_fecha((await request.form()).get("semana", ""), date.today()))
    with engine.begin() as c:
        n = c.execute(text("INSERT IGNORE INTO iw_rrhh_rutas (grupo_id, fecha, zona_id, zonas, nota, actualizado, actualizado_por) "
                           "SELECT grupo_id, DATE_ADD(fecha, INTERVAL 7 DAY), zona_id, zonas, nota, NOW(), :o FROM iw_rrhh_rutas WHERE fecha BETWEEN :d AND :h"),
                      {"o": _op(request), "d": ini - timedelta(days=7), "h": ini - timedelta(days=1)}).rowcount
    return _ir(f"{BASE}/rutas?semana={ini}", ok=f"Se copiaron {n} días de la semana anterior" if n else "", error="" if n else "La semana anterior no tiene ruta para copiar o ya estaba copiada")


# ================================================================ ASISTENCIA
def _mes(anio: int, mes: int):
    hoy = date.today()
    anio = anio if 2020 <= anio <= 2100 else hoy.year
    mes = mes if 1 <= mes <= 12 else hoy.month
    ini = date(anio, mes, 1)
    fin = (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return anio, mes, ini, fin


def _filtro_alcance(request, cond: list, p: dict, col="p"):
    """Supervisor o jefe: solo su gente (su rama y lo que registró), como en Personal. None = ve a todos."""
    a = _alcance(request)
    if a == "sin_grupo":
        cond.append(f"({col}.grupo_id IS NULL OR {col}.creado_por=:lid_alc)")
        p["lid_alc"] = _op(request)
    elif a is not None:
        rama, lid = a
        cond.append(f"({col}.id IN ({','.join(str(int(x)) for x in rama) or '0'}) OR {col}.creado_por=:lid_alc)")
        p["lid_alc"] = lid
    return a


def _grupos_visibles(request, activos=True):
    """Equipos: todos, o para un mando los que lidera su gente o donde está su gente."""
    rama = _rama_mando(request)
    act = "activo=1" if activos else "1=1"
    if rama is None:
        return filas(f"SELECT id, tipo, nombre FROM iw_rrhh_grupos WHERE {act} ORDER BY tipo DESC, nombre")
    lista = ",".join(str(int(i)) for i in rama) or "0"
    return filas(f"SELECT id, tipo, nombre FROM iw_rrhh_grupos WHERE {act} AND (lider_id IN ({lista}) OR id IN "
                 f"(SELECT grupo_id FROM iw_crm_personal WHERE id IN ({lista}) AND grupo_id IS NOT NULL)) ORDER BY tipo DESC, nombre")


def _gente_mes(ini, fin, grupo: str, rol: str, request=None):
    # Julio 17/12: el personal externo no marca asistencia
    cond, p = ["p.interno=0", "COALESCE(p.modalidad,'')<>'Externo'", "(p.activo=1 OR p.fecha_salida IS NULL OR p.fecha_salida >= :ini)", "(p.fecha_ingreso IS NULL OR p.fecha_ingreso <= :fin)"], {"ini": ini, "fin": fin}
    if grupo.isdigit():
        cond.append("p.grupo_id=:g"); p["g"] = int(grupo)
    if rol in ROLES:
        cond.append("p.rol=:r"); p["r"] = rol
    _filtro_alcance(request, cond, p)
    gente = filas(f"SELECT p.id, p.nombre, p.dni, p.rol, p.turno, p.jornada, p.bruto, p.fecha_ingreso, p.fecha_salida, p.activo, g.nombre grupo "
                  f"FROM iw_crm_personal p LEFT JOIN iw_rrhh_grupos g ON g.id=p.grupo_id WHERE {' AND '.join(cond)} "
                  f"ORDER BY p.activo DESC, g.nombre IS NULL, g.nombre, p.nombre", **p)
    # activos agrupados por equipo; los inactivos (salieron en el mes) van aparte al final
    for x in gente:
        x["seccion"] = "Activos" if x["activo"] else "Inactivos"
        if not x["activo"]:
            x["grupo"] = "Inactivos"
    return gente


@r.get(BASE + "/asistencia")
def asistencia(request: Request, anio: int = 0, mes: int = 0, grupo: str = "", rol: str = ""):
    tablas()
    anio, mes, ini, fin = _mes(anio, mes)
    dias = [ini + timedelta(days=i) for i in range((fin - ini).days + 1)]
    gente = _gente_mes(ini, fin, grupo, rol, request)
    marcas = {(int(x["personal_id"]), x["fecha"]): x for x in filas(
        "SELECT a.personal_id, a.fecha, a.marca, a.nota, a.marcado, o.nombre quien FROM iw_rrhh_asistencia a LEFT JOIN login o ON o.id=a.marcado_por "
        "WHERE a.fecha BETWEEN :d AND :h", d=ini, h=fin)}
    from . import acceso
    ver_montos = acceso.puede_permiso(request.state.op, "crm/planilla/montos")
    fer = feriados_rango(ini, fin)
    libres = {d: (fer.get(d) or "Domingo") for d in dias if d in fer or d.weekday() == 6}
    for p in gente:
        p["celdas"], cuenta = [], defaultdict(int)
        for d in dias:
            m = marcas.get((int(p["id"]), d))
            fuera = (p["fecha_ingreso"] and d < p["fecha_ingreso"]) or (p["fecha_salida"] and d > p["fecha_salida"]) \
                or (not p["activo"] and not p["fecha_salida"])  # inactivo sin fecha de salida: no se marca
            auto = d in libres and not m  # domingo o feriado sin marca: no laborable
            p["celdas"].append({"m": m["marca"] if m else ("Fe" if auto else ""), "fuera": fuera, "auto": d in libres,
                                "t": (f"{MARCAS[m['marca']][0]}{' · ' + m['nota'] if m['nota'] else ''} · marcó {m['quien'] or '—'} {m['marcado']:%d/%m %H:%M}"
                                      if m and m["marcado"] and m["marca"] in MARCAS else (f"No laborable: {libres[d]}" if auto else ""))})
            if m:
                cuenta[m["marca"]] += 1
            elif auto and not fuera:
                cuenta["Fe"] += 1
        p["cuenta"] = cuenta
        p["desc"] = round(float(p["bruto"] or 0) / 30 * cuenta["F"], 2) if ver_montos and p["bruto"] else None
    return _pagina(request, "rrhh_asistencia.html", pestanas=_pestanas(), pestana="asistencia", anio=anio, mes=mes, meses=MESES, dias=dias,
                   letras=[DIAS[d.weekday()][:2] for d in dias], gente=gente, marcas=MARCAS, libres=libres, roles=ROLES, grupo=grupo, rol=rol, base=BASE,
                   grupos=_grupos_visibles(request), hoy=date.today(),
                   puede=_puede(request, "asistencia/marcar"), ver_montos=ver_montos, anios=range(date.today().year - 1, date.today().year + 2))


@r.post(BASE + "/asistencia")
async def asistencia_guardar(request: Request):
    tablas()
    f = await request.form()
    anio, mes, ini, fin = _mes(int(f.get("anio") or 0), int(f.get("mes") or 0))
    validos = {int(x["id"]) for x in _gente_mes(ini, fin, "", "", request)}
    actuales = {(int(x["personal_id"]), x["fecha"]): x["marca"] for x in filas(
        "SELECT personal_id, fecha, marca FROM iw_rrhh_asistencia WHERE fecha BETWEEN :d AND :h", d=ini, h=fin)}
    cambios, libres_ = 0, feriados_rango(ini, fin)
    with engine.begin() as c:
        for k, v in f.items():
            m = re.fullmatch(r"c_(\d+)_(\d{1,2})", k)
            if not m or int(m[1]) not in validos or not 1 <= int(m[2]) <= fin.day:
                continue
            pid, dia, v = int(m[1]), date(anio, mes, int(m[2])), _CLAVES.get((v or "").strip().upper(), "")
            if v == "Fe" and (dia in libres_ or dia.weekday() == 6):
                v = ""  # en domingo o feriado «Fe» es lo de siempre: no se guarda
            if actuales.get((pid, dia), "") == v:
                continue
            if v in MARCAS:
                c.execute(text("INSERT INTO iw_rrhh_asistencia (personal_id, fecha, marca, marcado, marcado_por) VALUES (:p, :f, :m, NOW(), :o) "
                               "ON DUPLICATE KEY UPDATE marca=VALUES(marca), marcado=NOW(), marcado_por=VALUES(marcado_por)"),
                          {"p": pid, "f": dia, "m": v, "o": _op(request)})
            else:
                c.execute(text("DELETE FROM iw_rrhh_asistencia WHERE personal_id=:p AND fecha=:f"), {"p": pid, "f": dia})
            cambios += 1
    q = f"anio={anio}&mes={mes}" + "".join(f"&{k}={quote(f.get(k) or '')}" for k in ("grupo", "rol") if f.get(k))
    return _ir(f"{BASE}/asistencia?{q}", ok=f"Asistencia guardada ({cambios} cambios)")


# ---------------------------------------------------------------- feriados (calendario para asistencia)
def _edita_feriados(request) -> bool:
    """Calendario de toda la empresa: lo cambia quien marca asistencia y ve a todo el personal (admin ERP / RRHH), no un supervisor."""
    from . import crm
    return _puede(request, "asistencia/marcar") and crm._alcance_personal(request) is None


@r.get(BASE + "/asistencia/feriados")
def feriados(request: Request, anio: int = 0):
    tablas()
    anio = anio if 2020 <= anio <= 2100 else date.today().year
    lista = filas("SELECT fecha, nombre FROM iw_rrhh_feriados WHERE YEAR(fecha)=:a ORDER BY fecha", a=anio)
    for x in lista:
        x["dia"] = DIAS[x["fecha"].weekday()]
    return _pagina(request, "rrhh_feriados.html", pestanas=_pestanas(), pestana="asistencia", anio=anio, lista=lista, base=BASE,
                   puede=_edita_feriados(request), anios=range(date.today().year - 1, date.today().year + 3))


@r.post(BASE + "/asistencia/feriados")
async def feriados_guardar(request: Request):
    f = await request.form()
    anio = int(f.get("anio") or 0) or date.today().year
    volver = f"{BASE}/asistencia/feriados?anio={anio}"
    if not _edita_feriados(request):
        return _ir(volver, error="Solo el administrador del ERP cambia el calendario de feriados")
    try:
        fecha = date.fromisoformat(f.get("fecha") or "")
    except ValueError:
        return _ir(volver, error="Fecha no válida")
    nombre = " ".join((f.get("nombre") or "").split())[:100] or "Feriado"
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_rrhh_feriados (fecha, nombre) VALUES (:f, :n) ON DUPLICATE KEY UPDATE nombre=VALUES(nombre)"), {"f": fecha, "n": nombre})
    return _ir(f"{BASE}/asistencia/feriados?anio={fecha.year}", ok=f"Feriado {fecha:%d/%m/%Y} guardado")


@r.post(BASE + "/asistencia/feriados/borrar")
async def feriados_borrar(request: Request):
    f = await request.form()
    anio = int(f.get("anio") or 0) or date.today().year
    volver = f"{BASE}/asistencia/feriados?anio={anio}"
    if not _edita_feriados(request):
        return _ir(volver, error="Solo el administrador del ERP cambia el calendario de feriados")
    try:
        fecha = date.fromisoformat(f.get("fecha") or "")
    except ValueError:
        return _ir(volver, error="Fecha no válida")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_rrhh_feriados WHERE fecha=:f"), {"f": fecha})
    return _ir(volver, ok=f"Se quitó el feriado del {fecha:%d/%m/%Y}")


@r.post(BASE + "/asistencia/feriados/cargar")
async def feriados_cargar(request: Request):
    f = await request.form()
    anio = int(f.get("anio") or 0)
    anio = anio if 2020 <= anio <= 2100 else date.today().year
    volver = f"{BASE}/asistencia/feriados?anio={anio}"
    if not _edita_feriados(request):
        return _ir(volver, error="Solo el administrador del ERP cambia el calendario de feriados")
    tablas()
    n = cargar_feriados(anio)
    return _ir(volver, ok=f"Feriados nacionales {anio}: {n} agregados" + ("" if n else " (ya estaban todos)"))


# ================================================================ IMPORTAR EXCEL DE TRABAJADORES
_NOMBRE_DNI = re.compile(r"^\s*([A-Za-zÁÉÍÓÚÑáéíóúñ .()]+?)\s+\*?(\d{8})\s*$")


def _leer_excel(datos: bytes) -> list[dict]:
    """Asesores del Excel: «NOMBRE DNI» en la columna C de la hoja VENTAS (activos) y de «ex trabajadores» (inactivos)."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(datos), read_only=True, data_only=True)
    out, vistos = [], set()
    for hoja, activo in (("VENTAS", 1), ("ex trabajadores", 0)):
        if hoja not in wb.sheetnames:
            continue
        for fila_ in wb[hoja].iter_rows(min_row=1, max_col=3, values_only=True):
            v = fila_[2] if len(fila_) > 2 else None
            if not isinstance(v, str) or v.strip().lower().startswith("asesor"):
                continue
            m = _NOMBRE_DNI.match(v)
            if m:
                if m[2] in vistos:
                    continue
                vistos.add(m[2])
                out.append({"nombre": " ".join(m[1].split()).upper(), "dni": m[2], "activo": activo, "hoja": hoja})
            elif v.strip():
                out.append({"nombre": " ".join(v.split()).upper(), "dni": "", "activo": activo, "hoja": hoja})
    return out


@r.get(BASE + "/importar")
def importar_form(request: Request):
    return _pagina(request, "form.html", titulo="Importar trabajadores desde Excel", volver="/erp/personal", boton="Revisar archivo",
                   grupos=[("", [Campo("archivo", "Archivo Excel (.xlsx)", "archivo", requerido=True, placeholder=".xlsx")])],
                   valores={}, nota="Se leen los asesores de la hoja <b>VENTAS</b> (activos) y de <b>ex trabajadores</b> (inactivos), "
                                    "con el formato «NOMBRE DNI» de la columna C. Primero se muestra lo que se va a crear; nada se guarda hasta confirmar.")


@r.post(BASE + "/importar")
async def importar(request: Request):
    tablas()
    f = await request.form()
    if f.get("confirmar") == "1":
        tipo = valor("SELECT id FROM iw_crm_personal_tipos WHERE slug='ventas'") or valor("SELECT MIN(id) FROM iw_crm_personal_tipos")
        creados = 0
        for k in f.keys():
            m = re.fullmatch(r"p_(\d{8})", k)
            if not m or valor("SELECT COUNT(*) FROM iw_crm_personal WHERE dni=:d", d=m[1]):
                continue
            nombre = " ".join((f.get(f"nom_{m[1]}") or "").split()).upper()[:180]
            activo = 1 if f.get(f"act_{m[1]}") == "1" else 0
            if not nombre:
                continue
            crud.guardar("iw_crm_personal", "id", 0, {"dni": m[1], "nombre": nombre, "tipo_id": tipo, "rol": "vendedor", "activo": activo,
                                                      "actualizado": datetime.now()})
            creados += 1
        crud.log(0, _op(request), f"RRHH: importados {creados} trabajadores desde Excel")
        return _ir("/erp/personal", ok=f"Se crearon {creados} trabajadores. Completa su equipo, jornada y fecha de ingreso en cada ficha.")
    up = f.get("archivo")
    if up is None or not getattr(up, "filename", "").lower().endswith(".xlsx"):
        return _ir(BASE + "/importar", error="Sube el archivo .xlsx")
    try:
        lista = _leer_excel(up.file.read())
    except Exception:  # noqa: BLE001 - archivo dañado o con otro formato
        return _ir(BASE + "/importar", error="No se pudo leer el archivo. ¿Es un Excel .xlsx?")
    existentes = {x["dni"]: x["nombre"] for x in filas("SELECT dni, nombre FROM iw_crm_personal")}
    for x in lista:
        x["existe"] = existentes.get(x["dni"]) if x["dni"] else None
    return _pagina(request, "rrhh_importar.html", lista=lista, base=BASE,
                   nuevos=sum(1 for x in lista if x["dni"] and not x["existe"]))
