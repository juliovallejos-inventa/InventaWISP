"""ERP › Recursos humanos: empresas (RUC), documentos mensuales de cada empresa y boletas firmadas de cada trabajador.

Julio 18/12:
- Empresas: el grupo tiene varias; cada una se registra con su RUC y su régimen laboral por fechas (micro, pequeña,
  general), porque una empresa puede pasar de micro a pequeña y desde ahí cambian vacaciones, CTS y gratificaciones.
- Documentos de empresa: SCTR, Reporte Osiptel y Aporte por regulación MTC (y los tipos que se agreguen). Son mensuales;
  un tipo puede durar 1 o X meses (un documento cubre ese número de meses desde su periodo).
- Boletas: PDF firmado por trabajador y periodo; la empresa es la del tramo en que estaba ese mes (un trabajador puede
  pasar de un RUC a otro). El reporte del trabajador cruza boletas con adelantos (Pagos al personal), vacaciones tomadas
  (Panel de RRHH › ausencias) y CTS / gratificaciones que corresponden o no según el régimen de la empresa en ese periodo.
- Solo RRHH y admin ERP (llaves crm/rrhh_docs/* y crm/boletas/*, asignables a otros en Gestión de personal).

Reglas del régimen (Ley MYPE, D.S. 013-2013-PRODUCE):
  general  vacaciones 30 días/año · gratificación completa (julio y diciembre) · CTS completa (mayo y noviembre)
  pequeña  vacaciones 15 días/año · media gratificación · media CTS
  micro    vacaciones 15 días/año · sin gratificación · sin CTS
"""
import os
from datetime import date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy import text

from . import crud
from .db import engine, fila, filas, valor

r = APIRouter()
BASE = "/erp/rrhh"
ARCHIVOS = "/archivos/erp/rrhh"
MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
MES3 = ["", "Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Set", "Oct", "Nov", "Dic"]
REGIMENES = {"general": "Régimen general", "pequena": "Pequeña empresa", "micro": "Microempresa"}
TIPOS_BOLETA = {"mensual": "Mensual", "grati": "Gratificación", "cts": "CTS", "vacaciones": "Vacaciones", "liquidacion": "Liquidación"}
TIPOS_DOC_INICIALES = [("SCTR", 1, 1), ("Reporte Osiptel", 1, 0), ("Aporte por regulación MTC", 1, 1)]
EXT = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
_LISTO = False


def tablas():
    global _LISTO
    if _LISTO:
        return
    from . import crm, planilla, rrhh_panel
    crm.tablas()
    planilla.tablas()
    rrhh_panel.tablas()
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_empresas (id INT AUTO_INCREMENT PRIMARY KEY, ruc VARCHAR(11) NOT NULL, "
                       "razon_social VARCHAR(180) NOT NULL DEFAULT '', nombre_corto VARCHAR(60) NOT NULL DEFAULT '', activa TINYINT NOT NULL DEFAULT 1, "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP, UNIQUE KEY u_ruc (ruc))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_empresa_regimen (id INT AUTO_INCREMENT PRIMARY KEY, empresa_id INT NOT NULL, "
                       "desde DATE NOT NULL, regimen VARCHAR(10) NOT NULL, KEY e (empresa_id, desde))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_doc_tipos (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(80) NOT NULL, "
                       "meses INT NOT NULL DEFAULT 1, pide_monto TINYINT NOT NULL DEFAULT 0, empresas VARCHAR(255) NOT NULL DEFAULT '', "
                       "activo TINYINT NOT NULL DEFAULT 1, orden INT NOT NULL DEFAULT 0)"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_docs (id INT AUTO_INCREMENT PRIMARY KEY, empresa_id INT NOT NULL, tipo_id INT NOT NULL, "
                       "anio INT NOT NULL, mes INT NOT NULL, meses INT NOT NULL DEFAULT 1, archivo VARCHAR(255) NOT NULL DEFAULT '', "
                       "nombre VARCHAR(255) NOT NULL DEFAULT '', monto DECIMAL(10,2) NULL, constancia VARCHAR(60) NOT NULL DEFAULT '', "
                       "nota VARCHAR(255) NOT NULL DEFAULT '', subido_por INT NOT NULL DEFAULT 0, subido DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "KEY e (empresa_id, tipo_id, anio, mes))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_vinculos (id INT AUTO_INCREMENT PRIMARY KEY, personal_id INT NOT NULL, empresa_id INT NOT NULL, "
                       "desde DATE NOT NULL, hasta DATE NULL, modalidad VARCHAR(20) NOT NULL DEFAULT 'Planilla', creado_por INT NOT NULL DEFAULT 0, "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY p (personal_id), KEY e (empresa_id))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_rrhh_boletas (id INT AUTO_INCREMENT PRIMARY KEY, personal_id INT NOT NULL, empresa_id INT NOT NULL, "
                       "anio INT NOT NULL, mes INT NOT NULL, tipo VARCHAR(12) NOT NULL DEFAULT 'mensual', archivo VARCHAR(255) NOT NULL DEFAULT '', "
                       "nombre VARCHAR(255) NOT NULL DEFAULT '', neto DECIMAL(10,2) NULL, firmada TINYINT NOT NULL DEFAULT 1, "
                       "nota VARCHAR(255) NOT NULL DEFAULT '', subido_por INT NOT NULL DEFAULT 0, subido DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "KEY p (personal_id, anio, mes), KEY e (empresa_id, anio, mes))"))
        # «Otros» (Julio 18/12): documentos sueltos con nombre propio; no entran al control mensual
        c.execute(text("ALTER TABLE iw_rrhh_doc_tipos ADD COLUMN IF NOT EXISTS libre TINYINT NOT NULL DEFAULT 0"))
        c.execute(text("ALTER TABLE iw_rrhh_docs ADD COLUMN IF NOT EXISTS titulo VARCHAR(120) NOT NULL DEFAULT ''"))
        if not c.execute(text("SELECT COUNT(*) FROM iw_rrhh_doc_tipos WHERE libre=1")).scalar():
            c.execute(text("INSERT INTO iw_rrhh_doc_tipos (nombre, meses, pide_monto, libre, orden) VALUES ('Otros', 1, 1, 1, 999)"))
        if not c.execute(text("SELECT COUNT(*) FROM iw_rrhh_doc_tipos")).scalar():
            for i, (n, m, pm) in enumerate(TIPOS_DOC_INICIALES):
                c.execute(text("INSERT INTO iw_rrhh_doc_tipos (nombre, meses, pide_monto, orden) VALUES (:n,:m,:p,:o)"), {"n": n, "m": m, "p": pm, "o": i})
        # Las empresas que ya figuran en las fichas (Personal › RUC de empresa) se registran solas.
        for (ruc,) in c.execute(text("SELECT DISTINCT ruc_empresa FROM iw_crm_personal WHERE COALESCE(ruc_empresa,'')<>''")).all():
            c.execute(text("INSERT IGNORE INTO iw_rrhh_empresas (ruc, razon_social) VALUES (:r, '')"), {"r": ruc})
        if not c.execute(text("SELECT COUNT(*) FROM iw_rrhh_empresas WHERE ruc='20538955061'")).scalar() and \
                not c.execute(text("SELECT COUNT(*) FROM iw_rrhh_empresas")).scalar():
            c.execute(text("INSERT INTO iw_rrhh_empresas (ruc, razon_social, nombre_corto) VALUES ('20538955061', "
                           "'INVENTA TELECOMUNICACIONES E.I.R.L.', 'Inventa')"))
    _LISTO = True


# ---------------------------------------------------------------- utilidades
def _pagina(request, nombre, **ctx):
    from .main import pagina
    base = {"ok": request.query_params.get("ok", ""), "error": request.query_params.get("error", ""), "meses": MESES, "mes3": MES3,
            "regimenes": REGIMENES, "tipos_boleta": TIPOS_BOLETA, "base": BASE, "puede": lambda k: _puede(request, k)}
    return pagina(request, nombre, **{**base, **ctx})


def _ir(url, ok="", error=""):
    from . import ventas_campo as vc
    return vc._ir(url, ok=ok, error=error)


def _op(request) -> int:
    return int((request.state.op or {}).get("id") or 0)


def _puede(request, p: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, p if p.startswith("crm/") else "crm/" + p)


def _empresas(solo_activas=False):
    return filas("SELECT * FROM iw_rrhh_empresas" + (" WHERE activa=1" if solo_activas else "") + " ORDER BY activa DESC, nombre_corto, razon_social, ruc")


def _nombre_emp(e) -> str:
    return (e.get("nombre_corto") or e.get("razon_social") or "").strip() or f"RUC {e['ruc']}"


def regimen_en(empresa_id: int, d: date) -> str:
    """Régimen de la empresa vigente en la fecha d (si no se registró ninguno, régimen general)."""
    x = valor("SELECT regimen FROM iw_rrhh_empresa_regimen WHERE empresa_id=:e AND desde<=:d ORDER BY desde DESC LIMIT 1", e=empresa_id, d=d)
    return x or "general"


def _fin_mes(a: int, m: int) -> date:
    return date(a + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def tramos(p: dict) -> list[dict]:
    """Tramos de empresa del trabajador. Si RRHH no registró ninguno, se usa el RUC de su ficha desde su fecha de ingreso."""
    v = [dict(x) for x in filas("SELECT v.*, e.ruc, e.razon_social, e.nombre_corto FROM iw_rrhh_vinculos v JOIN iw_rrhh_empresas e ON e.id=v.empresa_id "
                                "WHERE v.personal_id=:p ORDER BY v.desde", p=p["id"])]
    if v:
        return v
    e = fila("SELECT * FROM iw_rrhh_empresas WHERE ruc=:r", r=p.get("ruc_empresa") or "-")
    if e and p.get("fecha_ingreso"):
        return [{"id": 0, "personal_id": p["id"], "empresa_id": e["id"], "desde": p["fecha_ingreso"], "hasta": p.get("fecha_salida"),
                 "modalidad": p.get("modalidad") or "Planilla", "ruc": e["ruc"], "razon_social": e["razon_social"], "nombre_corto": e["nombre_corto"],
                 "implicito": True}]
    return []


def empresa_en(p: dict, d: date, trs=None):
    for t in (trs if trs is not None else tramos(p)):
        if t["desde"] <= d and (not t["hasta"] or t["hasta"] >= d):
            return t
    return None


def _guardar_archivo(up, carpeta: str, prefijo: str) -> tuple[str, str]:
    datos = up.file.read()
    ext = os.path.splitext(up.filename or "")[1].lower()
    if ext not in EXT or (ext == ".pdf" and datos[:4] != b"%PDF"):
        raise ValueError(f"«{up.filename}»: debe ser un PDF válido o una imagen (JPG, PNG, WEBP)")
    if len(datos) > 15 * 1024 * 1024:
        raise ValueError(f"«{up.filename}»: no debe superar 15 MB")
    os.makedirs(os.path.join(ARCHIVOS, carpeta), exist_ok=True)
    rel = f"{carpeta}/{prefijo}-{datetime.now():%Y%m%d%H%M%S%f}{ext}"
    with open(os.path.join(ARCHIVOS, rel), "wb") as fh:
        fh.write(datos)
    return rel, (up.filename or "")[:250]


def _servir(rel: str, nombre: str):
    base = os.path.realpath(ARCHIVOS)
    q = os.path.realpath(os.path.join(base, rel or "-"))
    if not rel or not q.startswith(base + os.sep) or not os.path.isfile(q):
        return HTMLResponse("Archivo no encontrado", status_code=404)
    ext = os.path.splitext(q)[1].lower()
    return FileResponse(q, media_type=EXT.get(ext, "application/octet-stream"), filename=nombre or os.path.basename(q), content_disposition_type="inline")


def _borrar_archivo(rel: str):
    if rel:
        q = os.path.realpath(os.path.join(ARCHIVOS, rel))
        if q.startswith(os.path.realpath(ARCHIVOS) + os.sep) and os.path.isfile(q):
            os.remove(q)


def _log(texto: str, op: int):
    try:
        crud.log(0, op, texto[:250])
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- empresas
@r.get(BASE + "/empresas", response_class=HTMLResponse)
def empresas(request: Request):
    tablas()
    emp = [dict(e) for e in _empresas()]
    reg = {}
    for x in filas("SELECT * FROM iw_rrhh_empresa_regimen ORDER BY desde"):
        reg.setdefault(int(x["empresa_id"]), []).append(x)
    hoy = date.today()
    cnt = {int(x["empresa_id"]): int(x["n"]) for x in filas(
        "SELECT empresa_id, COUNT(DISTINCT personal_id) n FROM iw_rrhh_vinculos WHERE desde<=:h AND (hasta IS NULL OR hasta>=:h) GROUP BY empresa_id", h=hoy)}
    ficha = {x["ruc_empresa"]: int(x["n"]) for x in filas(
        "SELECT ruc_empresa, COUNT(*) n FROM iw_crm_personal WHERE activo=1 AND interno=0 AND COALESCE(ruc_empresa,'')<>'' GROUP BY ruc_empresa")}
    sin_ruc = valor("SELECT COUNT(*) FROM iw_crm_personal WHERE activo=1 AND interno=0 AND COALESCE(ruc_empresa,'')=''") or 0
    for e in emp:
        e["regs"] = reg.get(int(e["id"]), [])
        e["reg_hoy"] = regimen_en(int(e["id"]), hoy)
        e["n_personal"] = max(cnt.get(int(e["id"]), 0), ficha.get(e["ruc"], 0))
    return _pagina(request, "rrhh_empresas.html", titulo="Empresas (RUC)", emp=emp, sin_ruc=sin_ruc, hoy=hoy,
                   editar=_puede(request, "rrhh_docs/ajustes"))


@r.get(BASE + "/empresas/ruc.json")
def empresa_ruc(request: Request, ruc: str = ""):
    """Razón social desde SUNAT con el mismo proveedor de Clientes (Ajustes › General › Validación DNI/RUC)."""
    from fastapi.responses import JSONResponse
    from . import docid
    ruc = "".join(ch for ch in ruc if ch.isdigit())
    if len(ruc) != 11:
        return JSONResponse({"estado": "error", "salida": "El RUC debe tener 11 dígitos"})
    r_ = docid.consultar(ruc)
    if r_.get("estado") == "ok" and valor("SELECT id FROM iw_rrhh_empresas WHERE ruc=:r", r=ruc):
        r_["aviso"] = "Ese RUC ya está registrado"
    return JSONResponse(r_)


@r.post(BASE + "/empresas")
async def empresa_guardar(request: Request):
    tablas()
    f = await request.form()
    eid = int(f.get("id") or 0)
    ruc = "".join(ch for ch in str(f.get("ruc") or "") if ch.isdigit())
    try:
        if len(ruc) != 11 or ruc[:2] not in ("10", "15", "17", "20"):
            raise ValueError("El RUC debe tener 11 dígitos")
        if valor("SELECT id FROM iw_rrhh_empresas WHERE ruc=:r AND id<>:i", r=ruc, i=eid):
            raise ValueError("Ese RUC ya está registrado")
        d = {"ruc": ruc, "razon_social": (f.get("razon_social") or "").strip()[:180], "nombre_corto": (f.get("nombre_corto") or "").strip()[:60],
             "activa": 1 if str(f.get("activa", "1")) == "1" else 0}
        if not d["razon_social"]:  # se busca en SUNAT
            from . import docid
            q = docid.consultar(ruc)
            d["razon_social"] = ((q.get("data") or {}).get("nombre") or "")[:180]
            if not d["razon_social"]:
                raise ValueError(f"No se encontró la razón social del RUC {ruc} ({q.get('salida', '')}): escríbela a mano")
        with engine.begin() as c:
            if eid:
                viejo = c.execute(text("SELECT ruc FROM iw_rrhh_empresas WHERE id=:i"), {"i": eid}).scalar()
                c.execute(text("UPDATE iw_rrhh_empresas SET ruc=:ruc, razon_social=:razon_social, nombre_corto=:nombre_corto, activa=:activa WHERE id=:i"),
                          {**d, "i": eid})
                if viejo and viejo != ruc:  # las fichas siguen apuntando a la misma empresa
                    c.execute(text("UPDATE iw_crm_personal SET ruc_empresa=:n WHERE ruc_empresa=:v"), {"n": ruc, "v": viejo})
            else:
                eid = c.execute(text("INSERT INTO iw_rrhh_empresas (ruc, razon_social, nombre_corto, activa) VALUES (:ruc,:razon_social,:nombre_corto,:activa)"),
                                d).lastrowid
                c.execute(text("INSERT INTO iw_rrhh_empresa_regimen (empresa_id, desde, regimen) VALUES (:e, '2000-01-01', :r)"),
                          {"e": eid, "r": f.get("regimen") if f.get("regimen") in REGIMENES else "general"})
        _log(f"RRHH: empresa {ruc} guardada", _op(request))
    except ValueError as e:
        return _ir(BASE + "/empresas", error=str(e))
    return _ir(BASE + "/empresas", ok="Empresa guardada")


@r.post(BASE + "/empresas/{eid:int}/regimen")
async def regimen_agregar(request: Request, eid: int):
    tablas()
    f = await request.form()
    try:
        desde = date.fromisoformat(f.get("desde") or "")
        if f.get("regimen") not in REGIMENES:
            raise ValueError("Elige el régimen")
    except ValueError as e:
        return _ir(BASE + "/empresas", error=str(e) if "régimen" in str(e) else "Fecha no válida")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_rrhh_empresa_regimen WHERE empresa_id=:e AND desde=:d"), {"e": eid, "d": desde})
        c.execute(text("INSERT INTO iw_rrhh_empresa_regimen (empresa_id, desde, regimen) VALUES (:e,:d,:r)"), {"e": eid, "d": desde, "r": f.get("regimen")})
    _log(f"RRHH: empresa {eid} pasa a {REGIMENES[f.get('regimen')]} desde {desde:%d/%m/%Y}", _op(request))
    return _ir(BASE + "/empresas", ok=f"Desde el {desde:%d/%m/%Y}: {REGIMENES[f.get('regimen')]}")


@r.post(BASE + "/empresas/regimen/{rid:int}/editar")
async def regimen_editar(request: Request, rid: int):
    tablas()
    f = await request.form()
    try:
        desde = date.fromisoformat(f.get("desde") or "")
    except ValueError:
        return _ir(BASE + "/empresas", error="Fecha no válida")
    if f.get("regimen") not in REGIMENES:
        return _ir(BASE + "/empresas", error="Elige el régimen")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_rrhh_empresa_regimen SET desde=:d, regimen=:r WHERE id=:i"), {"d": desde, "r": f.get("regimen"), "i": rid})
    _log(f"RRHH: régimen {rid} editado ({REGIMENES[f.get('regimen')]} desde {desde:%d/%m/%Y})", _op(request))
    return _ir(BASE + "/empresas", ok=f"Desde el {desde:%d/%m/%Y}: {REGIMENES[f.get('regimen')]}")


@r.post(BASE + "/empresas/regimen/{rid:int}/quitar")
def regimen_quitar(request: Request, rid: int):
    tablas()
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_rrhh_empresa_regimen WHERE id=:i"), {"i": rid})
    return _ir(BASE + "/empresas", ok="Cambio de régimen quitado")


# ---------------------------------------------------------------- documentos de empresa
def _tipos_doc(activos=True):
    return filas("SELECT * FROM iw_rrhh_doc_tipos" + (" WHERE activo=1" if activos else "") + " ORDER BY orden, nombre")


def _aplica(t, eid: int) -> bool:
    ids = [x for x in (t["empresas"] or "").split(",") if x.strip()]
    return not ids or str(eid) in ids


@r.get(BASE + "/documentos", response_class=HTMLResponse)
def documentos(request: Request, anio: int = 0, empresa: int = 0):
    tablas()
    hoy = date.today()
    anio = anio or hoy.year
    emp = [e for e in _empresas(True) if not empresa or int(e["id"]) == empresa]
    tipos_todos = _tipos_doc()
    tipos = [t for t in tipos_todos if not t["libre"]]
    docs = [dict(x) for x in filas("SELECT d.*, l.nombre quien FROM iw_rrhh_docs d LEFT JOIN login l ON l.id=d.subido_por "
                                   "WHERE d.anio BETWEEN :a1 AND :a2 ORDER BY d.anio, d.mes, d.id", a1=anio - 3, a2=anio)]
    # celda (empresa, tipo, mes) cubierta por un documento: su periodo y los meses que dura
    cubre: dict[tuple, list] = {}
    for d in docs:
        for k in range(max(int(d["meses"] or 1), 1)):
            a, m = divmod(int(d["mes"]) - 1 + k, 12)
            if int(d["anio"]) + a == anio:
                cubre.setdefault((int(d["empresa_id"]), int(d["tipo_id"]), m + 1), []).append(d)
    # se controla desde el primer documento subido de cada empresa y tipo (antes no se marca como vencido)
    desde = {(int(x["empresa_id"]), int(x["tipo_id"])): (int(x["a"]), int(x["m"])) for x in filas(
        "SELECT empresa_id, tipo_id, MIN(anio*100+mes) DIV 100 a, MIN(anio*100+mes) MOD 100 m FROM iw_rrhh_docs GROUP BY empresa_id, tipo_id")}
    filas_ = []
    pend = venc = 0
    for e in emp:
        bloque = {"e": e, "nombre": _nombre_emp(e), "tipos": []}
        for t in tipos:
            if not _aplica(t, int(e["id"])):
                continue
            celdas = []
            for m in range(1, 13):
                ds = cubre.get((int(e["id"]), int(t["id"]), m), [])
                if ds:
                    estado = "ok"
                elif (anio, m) > (hoy.year, hoy.month):
                    estado = "fut"
                elif (anio, m) == (hoy.year, hoy.month):
                    estado = "pend"
                    pend += 1
                elif (anio, m) < desde.get((int(e["id"]), int(t["id"])), (hoy.year, hoy.month)):
                    estado = "fut"
                else:
                    estado = "venc"
                    venc += 1
                celdas.append({"m": m, "estado": estado, "docs": ds})
            bloque["tipos"].append({"t": t, "celdas": celdas})
        filas_.append(bloque)
    return _pagina(request, "rrhh_documentos.html", titulo="Documentos de empresa", anio=anio, empresa=empresa, filas_=filas_,
                   empresas=_empresas(True), tipos=tipos, tipos_todos=tipos_todos, anios=range(hoy.year - 3, hoy.year + 2), hoy=hoy, pend=pend, venc=venc,
                   otros=[d for d in sorted(docs, key=lambda x: (x["anio"], x["mes"]), reverse=True)
                          if int(d["tipo_id"]) in {int(t["id"]) for t in tipos_todos if t["libre"]} and int(d["anio"]) == anio
                          and (not empresa or int(d["empresa_id"]) == empresa)],
                   recientes=[d for d in sorted(docs, key=lambda x: x["subido"] or datetime.min, reverse=True)[:15]],
                   nombres={int(e["id"]): _nombre_emp(e) for e in _empresas()}, tnombres={int(t["id"]): t["nombre"] for t in _tipos_doc(False)},
                   subir=_puede(request, "rrhh_docs/subir"), borrar=_puede(request, "rrhh_docs/eliminar"), ajustes=_puede(request, "rrhh_docs/ajustes"))


@r.post(BASE + "/documentos")
async def documento_subir(request: Request):
    tablas()
    f = await request.form()
    volver = f"{BASE}/documentos?anio={f.get('anio') or ''}"
    try:
        eid, tid = int(f.get("empresa_id") or 0), int(f.get("tipo_id") or 0)
        t = fila("SELECT * FROM iw_rrhh_doc_tipos WHERE id=:i", i=tid)
        if not fila("SELECT id FROM iw_rrhh_empresas WHERE id=:i", i=eid) or not t:
            raise ValueError("Elige la empresa y el tipo de documento")
        a, m = (int(x) for x in (f.get("periodo") or "").split("-")[:2])
        meses = max(1, min(int(f.get("meses") or t["meses"] or 1), 36))
        titulo = (f.get("titulo") or "").strip()[:120]
        if t.get("libre") and not titulo:
            raise ValueError("Escribe el nombre del documento")
        ups = [u for u in f.getlist("archivo") if getattr(u, "filename", "")]
        if not ups:
            raise ValueError("Adjunta el archivo")
        monto = f.get("monto")
        for up in ups:
            rel, nom = _guardar_archivo(up, f"empresas/{eid}/{a}", f"{tid}-{a}{m:02d}")
            with engine.begin() as c:
                c.execute(text("INSERT INTO iw_rrhh_docs (empresa_id, tipo_id, anio, mes, meses, archivo, nombre, monto, constancia, nota, subido_por, titulo) "
                               "VALUES (:e,:t,:a,:m,:n,:ar,:no,:mo,:co,:nt,:op,:ti)"),
                          {"ti": titulo, "e": eid, "t": tid, "a": a, "m": m, "n": meses, "ar": rel, "no": nom,
                           "mo": Decimal(str(monto)) if monto not in (None, "") else None, "co": (f.get("constancia") or "")[:60],
                           "nt": (f.get("nota") or "")[:255], "op": _op(request)})
        _log(f"RRHH: {t['nombre']} {MES3[m]} {a} subido (empresa {eid})", _op(request))
    except (ValueError, TypeError) as e:
        return _ir(volver, error=str(e) if str(e) else "Revisa el periodo")
    return _ir(f"{BASE}/documentos?anio={a}", ok=f"{titulo or t['nombre']} de {MESES[m]} {a} guardado" + (f" (cubre {meses} meses)" if meses > 1 else ""))


@r.get(BASE + "/documentos/{did:int}/archivo")
def documento_archivo(request: Request, did: int):
    tablas()
    d = fila("SELECT archivo, nombre FROM iw_rrhh_docs WHERE id=:i", i=did)
    return _servir((d or {}).get("archivo"), (d or {}).get("nombre"))


@r.post(BASE + "/documentos/{did:int}/editar")
async def documento_editar(request: Request, did: int):
    """Corrige los datos del documento; si se adjunta otro archivo reemplaza al anterior."""
    tablas()
    f = await request.form()
    d = fila("SELECT * FROM iw_rrhh_docs WHERE id=:i", i=did)
    if not d:
        return _ir(BASE + "/documentos", error="Documento no encontrado")
    try:
        a, m = (int(x) for x in (f.get("periodo") or "").split("-")[:2])
        upd = {"i": did, "e": int(f.get("empresa_id") or d["empresa_id"]), "t": int(f.get("tipo_id") or d["tipo_id"]), "a": a, "m": m,
               "n": max(1, min(int(f.get("meses") or 1), 36)), "co": (f.get("constancia") or "")[:60], "nt": (f.get("nota") or "")[:255],
               "ti": (f.get("titulo") or "").strip()[:120],
               "mo": Decimal(str(f.get("monto"))) if f.get("monto") not in (None, "") else None, "ar": d["archivo"], "no": d["nombre"]}
        up = f.get("archivo")
        if getattr(up, "filename", ""):
            upd["ar"], upd["no"] = _guardar_archivo(up, f"empresas/{upd['e']}/{a}", f"{upd['t']}-{a}{m:02d}")
    except (ValueError, TypeError) as e:
        return _ir(f"{BASE}/documentos?anio={d['anio']}", error=str(e) or "Revisa el periodo")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_rrhh_docs SET empresa_id=:e, tipo_id=:t, anio=:a, mes=:m, meses=:n, constancia=:co, nota=:nt, monto=:mo, titulo=:ti, "
                       "archivo=:ar, nombre=:no WHERE id=:i"), upd)
    if upd["ar"] != d["archivo"]:
        _borrar_archivo(d["archivo"])
    _log(f"RRHH: documento {did} editado", _op(request))
    return _ir(f"{BASE}/documentos?anio={a}", ok="Documento actualizado")


@r.post(BASE + "/documentos/{did:int}/eliminar")
def documento_eliminar(request: Request, did: int):
    tablas()
    d = fila("SELECT * FROM iw_rrhh_docs WHERE id=:i", i=did)
    if d:
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_rrhh_docs WHERE id=:i"), {"i": did})
        _borrar_archivo(d["archivo"])
        _log(f"RRHH: documento {did} eliminado ({d['nombre']})", _op(request))
    return _ir(f"{BASE}/documentos?anio={(d or {}).get('anio') or ''}", ok="Documento eliminado")


@r.post(BASE + "/documentos/tipos")
async def tipo_guardar(request: Request):
    tablas()
    f = await request.form()
    tid = int(f.get("id") or 0)
    nombre = (f.get("nombre") or "").strip()[:80]
    if not nombre:
        return _ir(BASE + "/documentos", error="Escribe el nombre del tipo de documento")
    d = {"n": nombre, "m": max(1, min(int(f.get("meses") or 1), 36)), "p": 1 if f.get("pide_monto") else 0,
         "e": ",".join(str(int(x)) for x in f.getlist("empresas") if str(x).isdigit()), "a": 1 if str(f.get("activo", "1")) == "1" else 0}
    with engine.begin() as c:
        if tid:
            c.execute(text("UPDATE iw_rrhh_doc_tipos SET nombre=:n, meses=:m, pide_monto=:p, empresas=:e, activo=:a WHERE id=:i"), {**d, "i": tid})
        else:
            c.execute(text("INSERT INTO iw_rrhh_doc_tipos (nombre, meses, pide_monto, empresas, activo, orden) VALUES (:n,:m,:p,:e,:a,99)"), d)
    return _ir(BASE + "/documentos", ok=f"Tipo «{nombre}» guardado")


# ---------------------------------------------------------------- boletas
def _personal(solo_activos=False):
    return filas("SELECT id, dni, nombre, modalidad, ruc_empresa, fecha_ingreso, fecha_salida, activo FROM iw_crm_personal WHERE interno=0"
                 + (" AND activo=1" if solo_activos else "") + " ORDER BY nombre")


@r.get(BASE + "/boletas", response_class=HTMLResponse)
def boletas(request: Request, anio: int = 0, mes: int = 0, empresa: int = 0, tipo: str = "mensual"):
    tablas()
    hoy = date.today()
    anio, mes = anio or hoy.year, mes or hoy.month
    tipo = tipo if tipo in TIPOS_BOLETA else "mensual"
    ini, fin = date(anio, mes, 1), _fin_mes(anio, mes)
    emp = {int(e["id"]): e for e in _empresas()}
    bol = {}
    for b in filas("SELECT * FROM iw_rrhh_boletas WHERE anio=:a AND mes=:m AND tipo=:t", a=anio, m=mes, t=tipo):
        bol.setdefault(int(b["personal_id"]), []).append(b)
    gente = []
    for p in _personal():
        trs = tramos(p)
        t = empresa_en(p, fin, trs) or empresa_en(p, ini, trs)
        if not t and int(p["id"]) not in bol:
            continue
        if t and (t.get("modalidad") or "") not in ("Planilla", "") and int(p["id"]) not in bol:
            continue
        eid = int(t["empresa_id"]) if t else int(bol[int(p["id"])][0]["empresa_id"])
        if empresa and eid != empresa:
            continue
        gente.append({"p": p, "eid": eid, "emp": _nombre_emp(emp[eid]) if eid in emp else "?", "bol": bol.get(int(p["id"]), [])})
    sin_tramo = [p for p in _personal(True) if not tramos(p) and (p["modalidad"] or "") in ("Planilla", "")]
    return _pagina(request, "rrhh_boletas.html", titulo="Boletas", anio=anio, mes=mes, empresa=empresa, tipo=tipo, gente=gente,
                   empresas=_empresas(), anios=range(hoy.year - 4, hoy.year + 1), sin_tramo=sin_tramo, personal=_personal(),
                   subidas=sum(1 for g in gente if g["bol"]), faltan=sum(1 for g in gente if not g["bol"]),
                   subir=_puede(request, "boletas/subir"), borrar=_puede(request, "boletas/eliminar"))


def _crear_boleta(c, request, pid: int, eid: int, a: int, m: int, tipo: str, up, neto, nota: str):
    rel, nom = ("", "")
    if up is not None and getattr(up, "filename", ""):
        rel, nom = _guardar_archivo(up, f"personal/{pid}", f"{tipo}-{a}{m:02d}")
    c.execute(text("INSERT INTO iw_rrhh_boletas (personal_id, empresa_id, anio, mes, tipo, archivo, nombre, neto, nota, subido_por) "
                   "VALUES (:p,:e,:a,:m,:t,:ar,:no,:ne,:nt,:op)"),
              {"p": pid, "e": eid, "a": a, "m": m, "t": tipo, "ar": rel, "no": nom,
               "ne": Decimal(str(neto)) if neto not in (None, "") else None, "nt": (nota or "")[:255], "op": _op(request)})


@r.post(BASE + "/boletas")
async def boleta_subir(request: Request):
    """Una boleta (desde la lista del mes o la ficha del trabajador). Sin archivo queda como «pagada, sin boleta escaneada»."""
    tablas()
    f = await request.form()
    volver = f.get("volver") or f"{BASE}/boletas"
    try:
        pid = int(f.get("personal_id") or 0)
        p = fila("SELECT * FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
        if not p:
            raise ValueError("Elige al trabajador")
        a, m = (int(x) for x in (f.get("periodo") or "").split("-")[:2])
        tipo = f.get("tipo") if f.get("tipo") in TIPOS_BOLETA else "mensual"
        eid = int(f.get("empresa_id") or 0)
        if not eid:
            t = empresa_en(p, _fin_mes(a, m)) or empresa_en(p, date(a, m, 1))
            if not t:
                raise ValueError(f"{p['nombre']} no tiene empresa en {MESES[m]} {a}: registra su tramo de empresa o elige la empresa")
            eid = int(t["empresa_id"])
        up = f.get("archivo")
        if not getattr(up, "filename", "") and not f.get("sin_archivo"):
            raise ValueError("Adjunta la boleta firmada (PDF) o marca «sin archivo»")
        with engine.begin() as c:
            _crear_boleta(c, request, pid, eid, a, m, tipo, up, f.get("neto"), f.get("nota") or "")
        _log(f"RRHH: boleta {TIPOS_BOLETA[tipo]} {MES3[m]} {a} de {p['dni']}", _op(request))
    except (ValueError, TypeError) as e:
        return _ir(volver, error=str(e) or "Revisa el periodo")
    return _ir(volver, ok=f"Boleta {TIPOS_BOLETA[tipo].lower()} de {MESES[m]} {a} guardada para {p['nombre']}")


@r.post(BASE + "/boletas/masiva")
async def boletas_masiva(request: Request):
    """Varias boletas firmadas a la vez: cada archivo lleva el DNI en el nombre (p. ej. 70000001.pdf o 70000001_nov.pdf)."""
    import re
    tablas()
    f = await request.form()
    try:
        a, m = (int(x) for x in (f.get("periodo") or "").split("-")[:2])
    except (ValueError, TypeError):
        return _ir(BASE + "/boletas", error="Elige el periodo")
    tipo = f.get("tipo") if f.get("tipo") in TIPOS_BOLETA else "mensual"
    por_dni = {(p["dni"] or "").strip(): p for p in _personal()}
    ok, malos = 0, []
    for up in f.getlist("archivos"):
        if not getattr(up, "filename", ""):
            continue
        dni = next((d for d in re.findall(r"\d{8,11}", up.filename) if d in por_dni), None)
        if not dni:
            malos.append(f"{up.filename}: no tiene un DNI de Personal en el nombre")
            continue
        p = por_dni[dni]
        t = empresa_en(p, _fin_mes(a, m)) or empresa_en(p, date(a, m, 1))
        if not t:
            malos.append(f"{up.filename}: {p['nombre']} no tiene empresa en {MES3[m]} {a}")
            continue
        try:
            with engine.begin() as c:
                _crear_boleta(c, request, int(p["id"]), int(t["empresa_id"]), a, m, tipo, up, None, "")
            ok += 1
        except ValueError as e:
            malos.append(str(e))
    _log(f"RRHH: carga masiva de boletas {MES3[m]} {a}: {ok} guardadas", _op(request))
    url = f"{BASE}/boletas?anio={a}&mes={m}&tipo={tipo}"
    if malos:
        return _ir(url, ok=f"{ok} boletas guardadas" if ok else "", error=" · ".join(malos[:8]) + (f" · y {len(malos) - 8} más" if len(malos) > 8 else ""))
    return _ir(url, ok=f"{ok} boletas guardadas")


@r.get(BASE + "/boletas/{bid:int}/archivo")
def boleta_archivo(request: Request, bid: int):
    tablas()
    b = fila("SELECT archivo, nombre FROM iw_rrhh_boletas WHERE id=:i", i=bid)
    return _servir((b or {}).get("archivo"), (b or {}).get("nombre"))


@r.post(BASE + "/boletas/{bid:int}/editar")
async def boleta_editar(request: Request, bid: int):
    """Corrige periodo, tipo, empresa, neto o nota; si se adjunta otro PDF reemplaza al anterior."""
    tablas()
    f = await request.form()
    volver = f.get("volver") or f"{BASE}/boletas"
    b = fila("SELECT * FROM iw_rrhh_boletas WHERE id=:i", i=bid)
    if not b:
        return _ir(volver, error="Boleta no encontrada")
    try:
        a, m = (int(x) for x in (f.get("periodo") or "").split("-")[:2])
        upd = {"i": bid, "e": int(f.get("empresa_id") or b["empresa_id"]), "a": a, "m": m,
               "t": f.get("tipo") if f.get("tipo") in TIPOS_BOLETA else b["tipo"], "nt": (f.get("nota") or "")[:255],
               "ne": Decimal(str(f.get("neto"))) if f.get("neto") not in (None, "") else None, "ar": b["archivo"], "no": b["nombre"]}
        up = f.get("archivo")
        if getattr(up, "filename", ""):
            upd["ar"], upd["no"] = _guardar_archivo(up, f"personal/{b['personal_id']}", f"{upd['t']}-{a}{m:02d}")
    except (ValueError, TypeError) as e:
        return _ir(volver, error=str(e) or "Revisa el periodo")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_rrhh_boletas SET empresa_id=:e, anio=:a, mes=:m, tipo=:t, nota=:nt, neto=:ne, archivo=:ar, nombre=:no WHERE id=:i"), upd)
    if upd["ar"] != b["archivo"]:
        _borrar_archivo(b["archivo"])
    _log(f"RRHH: boleta {bid} editada (personal {b['personal_id']})", _op(request))
    return _ir(volver, ok="Boleta actualizada")


@r.post(BASE + "/boletas/{bid:int}/eliminar")
async def boleta_eliminar(request: Request, bid: int):
    tablas()
    f = await request.form()
    b = fila("SELECT * FROM iw_rrhh_boletas WHERE id=:i", i=bid)
    if b:
        with engine.begin() as c:
            c.execute(text("DELETE FROM iw_rrhh_boletas WHERE id=:i"), {"i": bid})
        _borrar_archivo(b["archivo"])
        _log(f"RRHH: boleta {bid} eliminada (personal {b['personal_id']})", _op(request))
    return _ir(f.get("volver") or f"{BASE}/boletas", ok="Boleta eliminada")


# ---------------------------------------------------------------- reporte del trabajador
def _meses_entre(a: date, b: date) -> int:
    return max(0, (b.year - a.year) * 12 + b.month - a.month + (1 if b.day >= a.day - 1 else 0))


def beneficios(p: dict, trs: list[dict], hasta: date) -> list[dict]:
    """Gratificaciones (jul/dic) y CTS (may/nov) desde su ingreso: si corresponden según el régimen de la empresa y si hay boleta."""
    if not trs:
        return []
    ini = min(t["desde"] for t in trs)
    bol = {(int(b["anio"]), int(b["mes"]), b["tipo"]) for b in filas("SELECT anio, mes, tipo FROM iw_rrhh_boletas WHERE personal_id=:p", p=p["id"])}
    out = []
    for a in range(ini.year, hasta.year + 1):
        for mes, tipo, sem_ini, sem_fin in ((5, "cts", date(a - 1, 11, 1), date(a, 4, 30)), (7, "grati", date(a, 1, 1), date(a, 6, 30)),
                                            (11, "cts", date(a, 5, 1), date(a, 10, 31)), (12, "grati", date(a, 7, 1), date(a, 12, 31))):
            pago = date(a, mes, 15)
            if pago > hasta + timedelta(days=31) or sem_fin < ini:
                continue
            t = empresa_en(p, min(sem_fin, hasta), trs) or empresa_en(p, sem_fin, trs)
            if not t:  # no estaba en ninguna empresa al cerrar el periodo de cálculo
                continue
            if (t.get("modalidad") or "Planilla") != "Planilla":
                continue
            # meses en esa misma empresa dentro del periodo (sumando sus tramos)
            meses = min(6, sum(_meses_entre(max(sem_ini, x["desde"]), min(sem_fin, x["hasta"] or sem_fin)) for x in trs
                               if int(x["empresa_id"]) == int(t["empresa_id"]) and x["desde"] <= sem_fin and (x["hasta"] or sem_fin) >= sem_ini
                               and (x.get("modalidad") or "Planilla") == "Planilla"))
            reg = regimen_en(int(t["empresa_id"]), sem_fin)
            if reg == "micro":
                corr, txt = False, "No corresponde (microempresa)"
            elif meses < 1:
                corr, txt = False, "No corresponde (menos de un mes en el periodo)"
            else:
                corr, txt = True, ("Media (pequeña empresa)" if reg == "pequena" else "Completa") + (f" · {meses} de 6 meses" if meses < 6 else "")
            pagada = (a, mes, tipo) in bol
            out.append({"anio": a, "mes": mes, "tipo": tipo, "nombre": f"{'CTS' if tipo == 'cts' else 'Gratificación'} {MESES[mes].lower()} {a}",
                        "empresa": _nombre_emp(t), "regimen": REGIMENES[reg], "corresponde": corr, "detalle": txt, "pagada": pagada,
                        "vencida": corr and not pagada and pago < date.today()})
    return out


def vacaciones(p: dict, trs: list[dict], hoy: date) -> dict:
    """Días ganados por cada año cumplido (30 en régimen general, 15 en micro y pequeña) y días tomados (ausencias de vacaciones)."""
    anios = []
    if trs:
        ing = min(t["desde"] for t in trs)
        k = 1
        while True:
            try:
                aniv = ing.replace(year=ing.year + k)
            except ValueError:
                aniv = ing.replace(year=ing.year + k, day=28)
            if aniv > hoy:
                break
            t = empresa_en(p, aniv - timedelta(days=1), trs)
            if t and (t.get("modalidad") or "Planilla") == "Planilla":
                reg = regimen_en(int(t["empresa_id"]), aniv - timedelta(days=1))
                anios.append({"aniv": aniv, "dias": 30 if reg == "general" else 15, "regimen": REGIMENES[reg], "empresa": _nombre_emp(t)})
            k += 1
    tomadas = [dict(x) for x in filas("SELECT desde, hasta, nota FROM iw_rrhh_ausencias WHERE personal_id=:p AND tipo='V' AND anulada=0 ORDER BY desde", p=p["id"])]
    for x in tomadas:
        x["dias"] = (x["hasta"] - x["desde"]).days + 1
    ganados = sum(x["dias"] for x in anios)
    usados = sum(x["dias"] for x in tomadas)
    return {"anios": anios, "tomadas": tomadas, "ganados": ganados, "usados": usados, "saldo": ganados - usados}


def adelantos(pid: int) -> dict:
    from . import planilla
    ad = [dict(x) for x in filas("SELECT * FROM iw_pla_adelantos WHERE personal_id=:p AND estado='Activo' ORDER BY fecha DESC", p=pid)]
    hoy = date.today()
    orden_hoy = hoy.year * 100 + hoy.month * 2 + (1 if hoy.day > 15 else 0)
    for a in ad:
        cs = filas("SELECT anio, mes, tipo, monto FROM iw_pla_cuotas WHERE adelanto_id=:a ORDER BY anio, mes, tipo", a=a["id"])
        a["cuotas"] = len(cs)
        pend = [c for c in cs if int(c["anio"]) * 100 + int(c["mes"]) * 2 + (1 if c["tipo"] == "F" else 0) > orden_hoy]
        a["pendiente"] = sum((Decimal(c["monto"]) for c in pend), Decimal(0))
        a["cuotas_pend"] = len(pend)
    saldo = planilla.saldos().get(pid, Decimal(0))
    return {"lista": ad, "pendiente": sum((a["pendiente"] for a in ad), Decimal(0)), "saldo": saldo}


@r.get(BASE + "/trabajador/{pid:int}", response_class=HTMLResponse)
def trabajador(request: Request, pid: int):
    tablas()
    p = fila("SELECT * FROM iw_crm_personal WHERE id=:i AND interno=0", i=pid)
    if not p:
        return _ir(BASE + "/boletas", error="Trabajador no encontrado")
    hoy = date.today()
    trs = tramos(p)
    emp = {int(e["id"]): _nombre_emp(e) for e in _empresas()}
    bols = [dict(b) for b in filas("SELECT b.*, l.nombre quien FROM iw_rrhh_boletas b LEFT JOIN login l ON l.id=b.subido_por "
                                   "WHERE b.personal_id=:p ORDER BY b.anio DESC, b.mes DESC, b.id DESC", p=pid)]
    # meses en planilla sin boleta mensual
    tiene = {(int(b["anio"]), int(b["mes"])) for b in bols if b["tipo"] == "mensual"}
    faltan = []
    for t in trs:
        if (t.get("modalidad") or "Planilla") != "Planilla":
            continue
        d = t["desde"].replace(day=1)
        tope = min(t["hasta"] or hoy, hoy)
        while d <= tope:
            if (d.year, d.month) != (hoy.year, hoy.month) and (d.year, d.month) not in tiene:
                faltan.append(f"{MES3[d.month]} {d.year}")
            d = (d + timedelta(days=32)).replace(day=1)
    montos = _puede(request, "planilla/montos") or _puede(request, "boletas/ver")
    return _pagina(request, "rrhh_trabajador.html", titulo=f"Boletas y beneficios · {p['nombre']}", p=p, trs=trs, emp=emp, bols=bols,
                   faltan=faltan, ben=beneficios(p, trs, hoy), vac=vacaciones(p, trs, hoy), ade=adelantos(pid) if montos else None,
                   empresas=_empresas(), hoy=hoy, subir=_puede(request, "boletas/subir"), borrar=_puede(request, "boletas/eliminar"),
                   volver=f"{BASE}/trabajador/{pid}")


@r.post(BASE + "/trabajador/{pid:int}/tramo")
async def tramo_agregar(request: Request, pid: int):
    """Tramo de empresa (desde / hasta). El primero que se registra reemplaza al que salía solo de la ficha."""
    tablas()
    f = await request.form()
    url = f"{BASE}/trabajador/{pid}"
    try:
        eid = int(f.get("empresa_id") or 0)
        e = fila("SELECT ruc FROM iw_rrhh_empresas WHERE id=:i", i=eid)
        if not e:
            raise ValueError("Elige la empresa")
        desde = date.fromisoformat(f.get("desde") or "")
        hasta = date.fromisoformat(f.get("hasta")) if f.get("hasta") else None
        if hasta and hasta < desde:
            raise ValueError("«Hasta» no puede ser antes de «Desde»")
        for t in filas("SELECT * FROM iw_rrhh_vinculos WHERE personal_id=:p", p=pid):
            if t["desde"] <= (hasta or date.max) and (t["hasta"] or date.max) >= desde:
                raise ValueError(f"Se cruza con el tramo del {t['desde']:%d/%m/%Y}" + (f" al {t['hasta']:%d/%m/%Y}" if t["hasta"] else " (actual)")
                                 + ": ponle fecha de fin primero")
        with engine.begin() as c:
            c.execute(text("INSERT INTO iw_rrhh_vinculos (personal_id, empresa_id, desde, hasta, modalidad, creado_por) VALUES (:p,:e,:d,:h,:m,:op)"),
                      {"p": pid, "e": eid, "d": desde, "h": hasta, "m": f.get("modalidad") or "Planilla", "op": _op(request)})
            if not hasta:  # tramo vigente: la ficha muestra ese RUC
                c.execute(text("UPDATE iw_crm_personal SET ruc_empresa=:r WHERE id=:i"), {"r": e["ruc"], "i": pid})
        _log(f"RRHH: tramo de empresa {e['ruc']} desde {desde} para personal {pid}", _op(request))
    except ValueError as ex:
        return _ir(url, error=str(ex) if "tramo" in str(ex) or "Elige" in str(ex) or "Hasta" in str(ex) else "Revisa las fechas")
    return _ir(url, ok="Tramo de empresa guardado")


@r.post(BASE + "/trabajador/{pid:int}/tramo/{tid:int}/cerrar")
async def tramo_cerrar(request: Request, pid: int, tid: int):
    tablas()
    f = await request.form()
    try:
        hasta = date.fromisoformat(f.get("hasta") or "")
    except ValueError:
        return _ir(f"{BASE}/trabajador/{pid}", error="Fecha no válida")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_rrhh_vinculos SET hasta=:h WHERE id=:i AND personal_id=:p AND desde<=:h"), {"h": hasta, "i": tid, "p": pid})
    return _ir(f"{BASE}/trabajador/{pid}", ok=f"Tramo cerrado al {hasta:%d/%m/%Y}")


@r.post(BASE + "/trabajador/{pid:int}/tramo/{tid:int}/quitar")
def tramo_quitar(request: Request, pid: int, tid: int):
    tablas()
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_rrhh_vinculos WHERE id=:i AND personal_id=:p"), {"i": tid, "p": pid})
    return _ir(f"{BASE}/trabajador/{pid}", ok="Tramo quitado")
