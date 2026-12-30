"""Clientes corporativos (Julio 20/12/2026), fase 1.

- Un corporativo es un cliente que ya existe (tabla usuarios) marcado como corporativo: no se crea otro tipo de cliente.
  Su ficha gana la pestaña «Corporativo» con datos de empresa, contactos y documentos.
- Contactos: varias personas por empresa, con cargo, roles (comercial, técnico, cobranza, firma) y si reciben facturas o avisos.
- Documentos: entidad aparte del cliente. Contrato, orden de servicio, adenda, acta u otro; cada uno con empresa emisora,
  fechas (firma, inicio, permanencia, vencimiento), renovación, tolerancia de facturas vencidas antes del corte
  (0 = más plazo: no entra al corte hasta que alguien lo decida), moneda, monto, servicios que cubre y archivos (PDF o fotos).
  Sirve también para subir los contratos antiguos que están en físico.
- Alertas de vencimiento a los 90, 60 y 30 días: en el panel, en la campana de alertas y por correo al responsable.
- Empresas del grupo (varios RUC emisores): se usa la misma lista de ERP › RRHH › Empresas (iw_rrhh_empresas), ampliada con
  dirección, teléfonos, correos, web, logo, cómo factura (Inventa ISP o directo en SUNAT) y sus cuentas bancarias.

Nada de esto toca los MikroTik ni la facturación electrónica.
"""
import os
import threading
import time
from datetime import date, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import text

from . import crud
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/corporativo"
ARCHIVOS = "/archivos/corporativo"
EXT = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
TIPOS = {"contrato": "Contrato", "orden": "Orden de servicio", "adenda": "Adenda", "acta": "Acta de instalación", "otro": "Otro"}
ESTADOS = {"por_firmar": "Por firmar", "vigente": "Vigente", "renovado": "Renovado", "terminado": "Terminado", "anulado": "Anulado"}
ROLES = {"comercial": "Comercial", "tecnico": "Técnico", "cobranza": "Cobranza", "firma": "Firma de contrato"}
MONEDAS = {"PEN": "Soles (S/)", "USD": "Dólares (US$)"}
TIPOS_CUENTA = {"corriente": "Corriente", "ahorros": "Ahorros", "detracciones": "Detracciones", "otra": "Otra"}
FACTURA_MODO = {"inventa": "Por Inventa ISP (Nubefact)", "sunat": "Directo en SUNAT"}
AVISOS = (90, 60, 30)


@una_vez
def tablas():
    from . import rrhh_docs
    rrhh_docs.tablas()  # iw_rrhh_empresas
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_clientes (cliente_id INT PRIMARY KEY, activo TINYINT NOT NULL DEFAULT 1, "
            "ruc VARCHAR(11) NOT NULL DEFAULT '', razon_social VARCHAR(180) NOT NULL DEFAULT '', nombre_comercial VARCHAR(120) NOT NULL DEFAULT '', "
            "rubro VARCHAR(80) NOT NULL DEFAULT '', responsable_id INT NOT NULL DEFAULT 0, empresa_id INT NOT NULL DEFAULT 0, "
            "notas TEXT, creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "actualizado DATETIME NULL) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_contactos (id INT AUTO_INCREMENT PRIMARY KEY, cliente_id INT NOT NULL, nombre VARCHAR(120) NOT NULL, "
            "cargo VARCHAR(80) NOT NULL DEFAULT '', roles VARCHAR(60) NOT NULL DEFAULT '', telefono VARCHAR(40) NOT NULL DEFAULT '', "
            "celular VARCHAR(40) NOT NULL DEFAULT '', correo VARCHAR(150) NOT NULL DEFAULT '', recibe_facturas TINYINT NOT NULL DEFAULT 0, "
            "recibe_avisos TINYINT NOT NULL DEFAULT 0, notas VARCHAR(255) NOT NULL DEFAULT '', activo TINYINT NOT NULL DEFAULT 1, "
            "creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY k_c (cliente_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_documentos (id INT AUTO_INCREMENT PRIMARY KEY, cliente_id INT NOT NULL, empresa_id INT NOT NULL DEFAULT 0, "
            "tipo VARCHAR(12) NOT NULL DEFAULT 'contrato', numero VARCHAR(60) NOT NULL DEFAULT '', titulo VARCHAR(200) NOT NULL DEFAULT '', "
            "padre_id INT NOT NULL DEFAULT 0, fecha_firma DATE NULL, inicio DATE NULL, meses INT NOT NULL DEFAULT 0, vence DATE NULL, "
            "renovacion VARCHAR(10) NOT NULL DEFAULT 'manual', renov_meses INT NOT NULL DEFAULT 12, tolerancia INT NOT NULL DEFAULT 2, "
            "moneda CHAR(3) NOT NULL DEFAULT 'PEN', monto DECIMAL(12,2) NOT NULL DEFAULT 0, igv TINYINT NOT NULL DEFAULT 1, "
            "plazo_instalacion INT NOT NULL DEFAULT 0, estado VARCHAR(12) NOT NULL DEFAULT 'vigente', notas TEXT, "
            "avisado INT NOT NULL DEFAULT 0, creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "actualizado DATETIME NULL, KEY k_c (cliente_id), KEY k_v (vence)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_doc_servicios (documento_id INT NOT NULL, servicio_id INT NOT NULL, "
            "PRIMARY KEY (documento_id, servicio_id), KEY k_s (servicio_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_doc_archivos (id INT AUTO_INCREMENT PRIMARY KEY, documento_id INT NOT NULL, "
            "clase VARCHAR(12) NOT NULL DEFAULT 'firmado', archivo VARCHAR(255) NOT NULL, nombre VARCHAR(255) NOT NULL DEFAULT '', "
            "subido_por INT NOT NULL DEFAULT 0, subido DATETIME DEFAULT CURRENT_TIMESTAMP, KEY k_d (documento_id)) DEFAULT CHARSET=utf8mb4"))
        # Empresas del grupo: misma lista que RRHH, con los datos que necesitan proformas y facturas
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_corp_contratos (documento_id INT PRIMARY KEY, proforma_id INT NOT NULL DEFAULT 0, "
                       "plantilla_version INT NOT NULL DEFAULT 1, datos MEDIUMTEXT, clausulas MEDIUMTEXT, condiciones MEDIUMTEXT, "
                       "actualizado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY k_p (proforma_id)) DEFAULT CHARSET=utf8mb4"))  # contratos.py
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_corp_actas (documento_id INT PRIMARY KEY, datos MEDIUMTEXT, "
                       "actualizado DATETIME DEFAULT CURRENT_TIMESTAMP) DEFAULT CHARSET=utf8mb4"))  # actas.py
        for col, tipo in (("direccion", "VARCHAR(200) NOT NULL DEFAULT ''"), ("telefonos", "VARCHAR(150) NOT NULL DEFAULT ''"),
                          ("correos", "VARCHAR(250) NOT NULL DEFAULT ''"), ("web", "VARCHAR(120) NOT NULL DEFAULT ''"),
                          ("logo", "VARCHAR(255) NOT NULL DEFAULT ''"), ("factura_modo", "VARCHAR(10) NOT NULL DEFAULT 'inventa'"),
                          ("firma", "VARCHAR(150) NOT NULL DEFAULT ''"), ("firma_dni", "VARCHAR(20) NOT NULL DEFAULT ''"), ("firma_cargo", "VARCHAR(100) NOT NULL DEFAULT ''"),
                          ("serie_proforma", "VARCHAR(10) NOT NULL DEFAULT 'PRF'")):
            c.execute(text(f"ALTER TABLE iw_rrhh_empresas ADD COLUMN IF NOT EXISTS {col} {tipo}"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_rrhh_empresa_cuentas (id INT AUTO_INCREMENT PRIMARY KEY, empresa_id INT NOT NULL, "
            "banco VARCHAR(60) NOT NULL, tipo VARCHAR(12) NOT NULL DEFAULT 'corriente', moneda CHAR(3) NOT NULL DEFAULT 'PEN', "
            "numero VARCHAR(40) NOT NULL DEFAULT '', cci VARCHAR(30) NOT NULL DEFAULT '', en_proforma TINYINT NOT NULL DEFAULT 1, "
            "orden INT NOT NULL DEFAULT 0, activa TINYINT NOT NULL DEFAULT 1, KEY k_e (empresa_id)) DEFAULT CHARSET=utf8mb4"))


# ---------------------------------------------------------------- utilidades
def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), base=BASE, **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


def _ficha(cid: int) -> str:
    return f"/clientes/{cid}?tab=corporativo"


def _op(request) -> int:
    return int((getattr(request.state, "op", None) or {}).get("id") or 0)


def puede(request, permiso: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(getattr(request.state, "op", None), "corporativo/" + permiso)


def _txt(v, n=200) -> str:
    return " ".join(str(v or "").split())[:n]


def _int(v, d=0) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return d


def _num(v) -> float:
    try:
        return round(float(str(v or "0").replace(",", "").replace("S/", "").replace("$", "").strip() or 0), 2)
    except ValueError:
        return 0.0


def _fecha(v):
    try:
        return datetime.strptime(str(v or "").strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def sumar_meses(d: date, n: int) -> date:
    import calendar
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _log(cid: int, op: int, texto: str):
    try:
        crud.log(cid, op, texto[:250])
    except Exception:  # noqa: BLE001
        pass


def situacion(d: dict, hoy: date | None = None) -> tuple[str, str]:
    """(clave, texto) del documento según su estado y su vencimiento."""
    hoy = hoy or date.today()
    est = d.get("estado") or "vigente"
    if est in ("anulado", "terminado", "por_firmar"):
        return est, ESTADOS[est]
    if d.get("tipo") == "acta":
        return est, "Conforme"
    v = d.get("vence")
    if v:
        if v < hoy:
            return "vencido", "Vencido"
        dias = (v - hoy).days
        if dias <= AVISOS[0]:
            return "por_vencer", f"Vence en {dias} días" if dias else "Vence hoy"
    return est, ESTADOS.get(est, est)


def es_corporativo(cid: int) -> bool:
    tablas()
    return bool(valor("SELECT activo FROM iw_corp_clientes WHERE cliente_id=:c", c=cid))


def empresas(solo_activas=True) -> list[dict]:
    tablas()
    return filas("SELECT * FROM iw_rrhh_empresas" + (" WHERE activa=1" if solo_activas else "") + " ORDER BY activa DESC, nombre_corto, razon_social")


def _nombre_emp(e) -> str:
    return ((e or {}).get("nombre_corto") or (e or {}).get("razon_social") or "").strip() or (f"RUC {e['ruc']}" if e else "")


def operadores() -> list[dict]:
    return filas("SELECT id, nombre, username FROM login WHERE estado=1 ORDER BY nombre")


# ---------------------------------------------------------------- archivos
def _guardar_archivo(up, carpeta: str, prefijo: str) -> tuple[str, str]:
    datos = up.file.read()
    ext = os.path.splitext(up.filename or "")[1].lower()
    if ext not in EXT or (ext == ".pdf" and datos[:4] != b"%PDF"):
        raise ValueError(f"«{up.filename}»: debe ser un PDF válido o una imagen (JPG, PNG, WEBP)")
    if len(datos) > 20 * 1024 * 1024:
        raise ValueError(f"«{up.filename}»: no debe superar 20 MB")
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


# ---------------------------------------------------------------- datos
def documentos(cid: int = 0, hoy: date | None = None) -> list[dict]:
    hoy = hoy or date.today()
    cond, p = ("WHERE d.cliente_id=:c" if cid else ""), {"c": cid}
    docs = [dict(x) for x in filas(
        "SELECT d.*, u.nombre cliente, e.nombre_corto emp_corto, e.razon_social emp_razon, e.ruc emp_ruc, "
        "(SELECT COUNT(*) FROM iw_corp_doc_archivos a WHERE a.documento_id=d.id) n_archivos, "
        "(SELECT COUNT(*) FROM iw_corp_doc_servicios s WHERE s.documento_id=d.id) n_servicios, "
        "(SELECT COUNT(*) FROM iw_corp_contratos k WHERE k.documento_id=d.id) hecho, "
        "(SELECT COUNT(*) FROM iw_corp_actas k WHERE k.documento_id=d.id) hecha, p.numero padre_numero, p.tipo padre_tipo "
        "FROM iw_corp_documentos d LEFT JOIN usuarios u ON u.id=d.cliente_id LEFT JOIN iw_rrhh_empresas e ON e.id=d.empresa_id "
        f"LEFT JOIN iw_corp_documentos p ON p.id=d.padre_id {cond} ORDER BY (d.vence IS NULL), d.vence, d.id DESC", **p)]
    for d in docs:
        d["sit"], d["sit_txt"] = situacion(d, hoy)
        d["ver"] = f"{BASE}/contratos/{d['id']}" if d["hecho"] else f"{BASE}/actas/{d['id']}" if d["hecha"] else ""
        d["tipo_txt"] = TIPOS.get(d["tipo"], d["tipo"])
        d["emp"] = (d.get("emp_corto") or d.get("emp_razon") or "").strip()
        d["dias"] = (d["vence"] - hoy).days if d.get("vence") else None
    return docs


def datos_ficha(cid: int, request: Request | None = None) -> dict:
    """Lo que muestra la pestaña Corporativo de la ficha del cliente."""
    tablas()
    corp = fila("SELECT * FROM iw_corp_clientes WHERE cliente_id=:c", c=cid)
    contactos = filas("SELECT * FROM iw_corp_contactos WHERE cliente_id=:c AND activo=1 ORDER BY recibe_facturas DESC, nombre", c=cid)
    docs = documentos(cid)
    archivos = {}
    for a in filas("SELECT a.*, l.nombre por FROM iw_corp_doc_archivos a LEFT JOIN login l ON l.id=a.subido_por "
                   "WHERE a.documento_id IN (SELECT id FROM iw_corp_documentos WHERE cliente_id=:c) ORDER BY a.id", c=cid):
        archivos.setdefault(int(a["documento_id"]), []).append(a)
    srv_doc = {}
    for x in filas("SELECT ds.documento_id, ds.servicio_id FROM iw_corp_doc_servicios ds JOIN iw_corp_documentos d ON d.id=ds.documento_id "
                   "WHERE d.cliente_id=:c", c=cid):
        srv_doc.setdefault(int(x["documento_id"]), []).append(int(x["servicio_id"]))
    servicios = filas("SELECT s.id, s.tiposervicio, s.costo, s.ip, s.pppuser, COALESCE(p.plan, NULLIF(s.descripcion,''), pr.producto) nombre "
                      "FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil AND s.tiposervicio='internet' "
                      "LEFT JOIN productos pr ON pr.id=s.idperfil AND s.tiposervicio='otro' WHERE s.idcliente=:c ORDER BY s.id", c=cid)
    vigentes = [d for d in docs if d["sit"] in ("vigente", "renovado", "por_vencer")]
    prox = min((d for d in vigentes if d.get("vence")), key=lambda d: d["vence"], default=None)
    return {"corp": corp, "contactos": contactos, "docs": docs, "archivos": archivos, "srv_doc": srv_doc, "servicios_corp": servicios,
            "corp_prox": prox, "corp_vigentes": len(vigentes), "empresas": empresas(), "operadores": operadores(),
            "TIPOS": TIPOS, "ESTADOS": ESTADOS, "ROLES": ROLES, "MONEDAS": MONEDAS,
            "corp_editar": bool(request and puede(request, "clientes/editar")),
            "corp_doc_editar": bool(request and puede(request, "documentos/editar")),
            "corp_doc_eliminar": bool(request and puede(request, "documentos/eliminar")),
            "hoy": date.today(), **_proformas_ficha(cid, request)}


def _proformas_ficha(cid: int, request) -> dict:
    """Proformas del cliente en la ficha: cada uno ve las suyas; el admin y quien tenga crm/proformas/todas, todas."""
    from . import acceso, proformas
    op = getattr(request, "state", None) and getattr(request.state, "op", None) if request else None
    if not (op and (acceso.es_libre(op) or acceso.puede_permiso(op, "crm/proformas/crear"))):
        return {"pf_puede": False, "proformas": []}
    lst = proformas.de_cliente(cid)
    if not proformas.ve_todas(request):
        lst = [x for x in lst if int(x["creado_por"] or 0) == int(op.get("id") or 0)]
    dueno = proformas.cartera_ajena(request, cid)
    return {"pf_puede": not dueno, "pf_cartera": dueno, "proformas": lst}


def resumen(hoy: date | None = None) -> dict:
    """Cifras del panel y de las alertas."""
    tablas()
    hoy = hoy or date.today()
    docs = documentos(hoy=hoy)
    activos = [d for d in docs if d["sit"] not in ("anulado", "terminado")]
    corp = filas("SELECT cliente_id FROM iw_corp_clientes WHERE activo=1")
    con_doc = {int(d["cliente_id"]) for d in activos if d["sit"] != "por_firmar"}
    return {"n_corp": len(corp), "vencidos": [d for d in activos if d["sit"] == "vencido"],
            "por_vencer": [d for d in activos if d["sit"] == "por_vencer"],
            "por_firmar": [d for d in activos if d["sit"] == "por_firmar"],
            "vigentes": [d for d in activos if d["sit"] in ("vigente", "renovado", "por_vencer")],
            "sin_doc": [int(x["cliente_id"]) for x in corp if int(x["cliente_id"]) not in con_doc]}


# ---------------------------------------------------------------- panel y listados
@r.get(BASE, response_class=HTMLResponse)
def panel(request: Request, q: str = "", resp: int = 0, ver: str = ""):
    tablas()
    hoy = date.today()
    lista = [dict(x) for x in filas(
        "SELECT c.*, u.nombre, u.estado, u.cedula, u.correo, u.movil, l.nombre responsable, e.nombre_corto emp_corto, e.razon_social emp_razon, "
        "(SELECT COUNT(*) FROM iw_corp_contactos k WHERE k.cliente_id=c.cliente_id AND k.activo=1) n_contactos, "
        "(SELECT COALESCE(SUM(s.costo),0) FROM tblservicios s WHERE s.idcliente=c.cliente_id) mensual "
        "FROM iw_corp_clientes c JOIN usuarios u ON u.id=c.cliente_id LEFT JOIN login l ON l.id=c.responsable_id "
        "LEFT JOIN iw_rrhh_empresas e ON e.id=c.empresa_id WHERE c.activo=1 ORDER BY u.nombre")]
    docs = documentos(hoy=hoy)
    por_cli = {}
    for d in docs:
        por_cli.setdefault(int(d["cliente_id"]), []).append(d)
    for x in lista:
        ds = [d for d in por_cli.get(int(x["cliente_id"]), []) if d["sit"] not in ("anulado", "terminado")]
        x["n_docs"] = len(ds)
        vig = [d for d in ds if d.get("vence") and d["sit"] in ("vigente", "renovado", "por_vencer", "vencido")]
        x["prox"] = min(vig, key=lambda d: d["vence"]) if vig else None
        x["alerta"] = "rojo" if any(d["sit"] == "vencido" for d in ds) else "ambar" if any(d["sit"] == "por_vencer" for d in ds) else \
            "gris" if not ds else ""
    if q:
        ql = q.lower()
        lista = [x for x in lista if ql in " ".join(str(x.get(k) or "") for k in ("nombre", "razon_social", "nombre_comercial", "ruc", "cedula", "cliente_id")).lower()]
    if resp:
        lista = [x for x in lista if int(x["responsable_id"] or 0) == resp]
    if ver == "alerta":
        lista = [x for x in lista if x["alerta"] in ("rojo", "ambar")]
    elif ver == "sin_doc":
        lista = [x for x in lista if not x["n_docs"]]
    return _pagina(request, "corp_panel.html", titulo="Clientes corporativos", lista=lista, res=resumen(hoy), q=q, resp=resp, ver=ver,
                   operadores=operadores(), hoy=hoy, editar=puede(request, "clientes/editar"))


@r.get(BASE + "/documentos", response_class=HTMLResponse)
def lista_documentos(request: Request, sit: str = "", tipo: str = "", emp: int = 0, mes: str = "", q: str = ""):
    tablas()
    docs = documentos()
    if sit:
        docs = [d for d in docs if d["sit"] == sit or (sit == "activos" and d["sit"] not in ("anulado", "terminado"))]
    if tipo:
        docs = [d for d in docs if d["tipo"] == tipo]
    if emp:
        docs = [d for d in docs if int(d["empresa_id"] or 0) == emp]
    if mes and len(mes) == 7:
        docs = [d for d in docs if d.get("vence") and d["vence"].strftime("%Y-%m") == mes]
    if q:
        ql = q.lower()
        docs = [d for d in docs if ql in " ".join(str(d.get(k) or "") for k in ("cliente", "numero", "titulo", "cliente_id")).lower()]
    if request.query_params.get("csv"):
        import csv
        import io
        b = io.StringIO()
        w = csv.writer(b)
        w.writerow(["ID", "Cliente", "Tipo", "Número", "Título", "Empresa emisora", "Firma", "Inicio", "Meses", "Vence", "Situación",
                    "Moneda", "Monto mensual", "Tolerancia (facturas)", "Archivos"])
        for d in docs:
            w.writerow([d["id"], d["cliente"], d["tipo_txt"], d["numero"], d["titulo"], d["emp"], d["fecha_firma"] or "", d["inicio"] or "",
                        d["meses"], d["vence"] or "", d["sit_txt"], d["moneda"], d["monto"], d["tolerancia"], d["n_archivos"]])
        return Response("\ufeff" + b.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=documentos_corporativos.csv"})
    return _pagina(request, "corp_documentos.html", titulo="Documentos corporativos", docs=docs, sit=sit, tipo=tipo, emp=emp, mes=mes, q=q,
                   empresas=empresas(False), TIPOS=TIPOS)


@r.get(BASE + "/buscar.json")
def buscar_cliente(request: Request, q: str = ""):
    """Para «Agregar corporativo»: clientes que todavía no están marcados."""
    from fastapi.responses import JSONResponse
    q = _txt(q, 60)
    if len(q) < 2:
        return JSONResponse([])
    tablas()
    pat = f"%{q}%"
    xs = filas("SELECT u.id, u.nombre, u.cedula, u.estado FROM usuarios u LEFT JOIN iw_corp_clientes c ON c.cliente_id=u.id AND c.activo=1 "
               "WHERE c.cliente_id IS NULL AND (u.nombre LIKE :p OR u.cedula LIKE :p OR u.id=:i) ORDER BY u.nombre LIMIT 15",
               p=pat, i=_int(q, -1))
    return JSONResponse([{"id": x["id"], "nombre": x["nombre"], "doc": x["cedula"] or "", "estado": x["estado"]} for x in xs])


def _dig(v) -> str:
    return "".join(ch for ch in str(v or "") if ch.isdigit())


def seguir_ficha(cid: int, antes: dict, ahora: dict, op: int):
    """Cambió el RUC o el nombre en la ficha: los datos de empresa lo siguen si venían de la ficha (si se escribieron aparte, no se tocan).
    Las proformas ya hechas conservan sus datos; las nuevas salen con los actuales."""
    tablas()
    c = fila("SELECT ruc, razon_social FROM iw_corp_clientes WHERE cliente_id=:c", c=cid)
    if not c:
        return
    va, vn = _dig(antes.get("cedula")), _dig(ahora.get("cedula", antes.get("cedula")))
    na, nn = (" ".join(str(x or "").split()) for x in (antes.get("nombre"), ahora.get("nombre", antes.get("nombre"))))
    d = {}
    if va != vn and len(vn) == 11 and c["ruc"] in ("", va):
        d["ruc"] = vn
    if nn and na != nn and ("ruc" in d or " ".join((c["razon_social"] or "").split()).upper() in ("", na.upper())):
        d["razon_social"] = nn[:180]
    if not d:
        return
    with engine.begin() as x:
        x.execute(text("UPDATE iw_corp_clientes SET " + ", ".join(f"{k}=:{k}" for k in d) + ", actualizado=NOW() WHERE cliente_id=:c"), {**d, "c": cid})
    _log(cid, op, "Datos de empresa (Corporativo) actualizados desde la ficha: " + "; ".join(f"{c[k] or '-'} -> {v}" for k, v in d.items()))


# ---------------------------------------------------------------- marcar / datos de empresa
@r.post(BASE + "/cliente/{cid:int}/marcar")
async def marcar(request: Request, cid: int):
    tablas()
    f = await request.form()
    u = fila("SELECT id, nombre, cedula FROM usuarios WHERE id=:c", c=cid)
    if not u:
        return _ir(BASE, error="Cliente no encontrado")
    ruc = _dig(f.get("ruc") or u["cedula"])
    if f.get("editar"):  # Julio 21/12: el RUC corporativo solo se reemplaza por el que tenga la ficha del cliente
        act = (fila("SELECT ruc FROM iw_corp_clientes WHERE cliente_id=:c", c=cid) or {}).get("ruc") or ""
        if _dig(f.get("ruc")) not in ("", act, _dig(u["cedula"])):
            return _ir(_ficha(cid), error="El RUC se cambia primero en la ficha del cliente (Resumen): no se guardó ningún cambio")
    d = {"c": cid, "ruc": ruc if len(ruc) == 11 else "", "rs": _txt(f.get("razon_social") or (u["nombre"] if len(ruc) == 11 else ""), 180),
         "nc": _txt(f.get("nombre_comercial"), 120), "rb": _txt(f.get("rubro"), 80), "resp": _int(f.get("responsable_id")) or _op(request),
         "emp": _int(f.get("empresa_id")), "n": str(f.get("notas") or "")[:2000], "op": _op(request)}
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_corp_clientes (cliente_id, activo, ruc, razon_social, nombre_comercial, rubro, responsable_id, empresa_id, notas, creado_por) "
                       "VALUES (:c, 1, :ruc, :rs, :nc, :rb, :resp, :emp, :n, :op) ON DUPLICATE KEY UPDATE activo=1, ruc=:ruc, razon_social=:rs, "
                       "nombre_comercial=:nc, rubro=:rb, responsable_id=:resp, empresa_id=:emp, notas=:n, actualizado=NOW()"), d)
    _log(cid, _op(request), "Marcado como cliente corporativo" if not f.get("editar") else "Datos corporativos actualizados")
    return _ir(_ficha(cid) if f.get("volver") != "panel" else BASE, ok="Datos corporativos guardados" if f.get("editar") else "Cliente marcado como corporativo")


@r.post(BASE + "/cliente/{cid:int}/desmarcar")
def desmarcar(request: Request, cid: int):
    tablas()
    with engine.begin() as c:
        c.execute(text("UPDATE iw_corp_clientes SET activo=0, actualizado=NOW() WHERE cliente_id=:c"), {"c": cid})
    _log(cid, _op(request), "Ya no es cliente corporativo (sus contactos y documentos se conservan)")
    return _ir(BASE, ok="Quitado de corporativos. Sus contactos y documentos se conservan.")


@r.get(BASE + "/cliente/{cid:int}")
def ir_ficha(cid: int):
    return RedirectResponse(_ficha(cid), status_code=303)


# ---------------------------------------------------------------- contactos
def _contacto_form(f) -> dict:
    roles = [x for x in f.getlist("roles") if x in ROLES]
    d = {"nombre": _txt(f.get("nombre"), 120), "cargo": _txt(f.get("cargo"), 80), "roles": ",".join(roles),
         "telefono": _txt(f.get("telefono"), 40), "celular": _txt(f.get("celular"), 40), "correo": _txt(f.get("correo"), 150).lower(),
         "recibe_facturas": 1 if f.get("recibe_facturas") else 0, "recibe_avisos": 1 if f.get("recibe_avisos") else 0,
         "notas": _txt(f.get("notas"), 255)}
    if not d["nombre"]:
        raise ValueError("Escribe el nombre del contacto")
    if d["correo"] and ("@" not in d["correo"] or " " in d["correo"]):
        raise ValueError("El correo no es válido")
    if d["recibe_facturas"] and not d["correo"]:
        raise ValueError("Para recibir facturas el contacto necesita correo")
    return d


@r.post(BASE + "/cliente/{cid:int}/contactos")
@r.post(BASE + "/cliente/{cid:int}/contactos/{kid:int}")
async def contacto_guardar(request: Request, cid: int, kid: int = 0):
    tablas()
    try:
        d = _contacto_form(await request.form())
        with engine.begin() as c:
            if kid:
                c.execute(text("UPDATE iw_corp_contactos SET " + ", ".join(f"{k}=:{k}" for k in d) + " WHERE id=:id AND cliente_id=:c"),
                          {**d, "id": kid, "c": cid})
            else:
                c.execute(text("INSERT INTO iw_corp_contactos (cliente_id, creado_por, " + ", ".join(d) + ") VALUES (:c, :op, " +
                               ", ".join(f":{k}" for k in d) + ")"), {**d, "c": cid, "op": _op(request)})
        _log(cid, _op(request), f"Contacto corporativo {'editado' if kid else 'agregado'}: {d['nombre']}")
    except ValueError as e:
        return _ir(_ficha(cid) + "&sub=contactos", error=str(e))
    return _ir(_ficha(cid) + "&sub=contactos", ok="Contacto guardado")


@r.post(BASE + "/cliente/{cid:int}/contactos/{kid:int}/quitar")
def contacto_quitar(request: Request, cid: int, kid: int):
    tablas()
    n = valor("SELECT nombre FROM iw_corp_contactos WHERE id=:i AND cliente_id=:c", i=kid, c=cid)
    with engine.begin() as c:
        c.execute(text("UPDATE iw_corp_contactos SET activo=0 WHERE id=:i AND cliente_id=:c"), {"i": kid, "c": cid})
    _log(cid, _op(request), f"Contacto corporativo quitado: {n}")
    return _ir(_ficha(cid) + "&sub=contactos", ok="Contacto quitado")


def correos_facturas(cid: int) -> list[str]:
    """Correos de los contactos que reciben facturas (para el envío de comprobantes en la fase de facturación)."""
    tablas()
    return [x["correo"] for x in filas("SELECT correo FROM iw_corp_contactos WHERE cliente_id=:c AND activo=1 AND recibe_facturas=1 "
                                       "AND correo LIKE '%@%'", c=cid)]


# ---------------------------------------------------------------- documentos
def _doc_form(f, cid: int) -> dict:
    tipo = f.get("tipo") if f.get("tipo") in TIPOS else "contrato"
    inicio, meses = _fecha(f.get("inicio")), max(0, min(_int(f.get("meses")), 240))
    vence = _fecha(f.get("vence"))
    if inicio and meses and not f.get("vence_manual"):
        vence = sumar_meses(inicio, meses)
    padre = _int(f.get("padre_id"))
    if padre and not valor("SELECT id FROM iw_corp_documentos WHERE id=:p AND cliente_id=:c", p=padre, c=cid):
        padre = 0
    if tipo == "adenda" and padre and not inicio:
        inicio = None
    est = f.get("estado") if f.get("estado") in ESTADOS else "vigente"
    d = {"tipo": tipo, "numero": _txt(f.get("numero"), 60), "titulo": _txt(f.get("titulo"), 200), "padre_id": padre,
         "empresa_id": _int(f.get("empresa_id")), "fecha_firma": _fecha(f.get("fecha_firma")), "inicio": inicio, "meses": meses, "vence": vence,
         "renovacion": "auto" if f.get("renovacion") == "auto" else "manual", "renov_meses": max(1, min(_int(f.get("renov_meses"), 12), 120)),
         "tolerancia": max(0, min(_int(f.get("tolerancia"), 2), 24)), "moneda": "USD" if f.get("moneda") == "USD" else "PEN",
         "monto": _num(f.get("monto")), "igv": 0 if f.get("sin_igv") else 1, "plazo_instalacion": max(0, min(_int(f.get("plazo_instalacion")), 365)),
         "estado": est, "notas": str(f.get("notas") or "")[:4000]}
    if not d["numero"] and not d["titulo"]:
        raise ValueError("Escribe el número o el título del documento")
    if vence and inicio and vence < inicio:
        raise ValueError("La fecha de vencimiento no puede ser anterior al inicio")
    return d


@r.get(BASE + "/cliente/{cid:int}/documentos/nuevo", response_class=HTMLResponse)
@r.get(BASE + "/documentos/{did:int}/editar", response_class=HTMLResponse)
def doc_form(request: Request, cid: int = 0, did: int = 0):
    tablas()
    doc = dict(fila("SELECT * FROM iw_corp_documentos WHERE id=:i", i=did) or {}) if did else {}
    if did and not doc:
        return HTMLResponse("Documento no encontrado", status_code=404)
    cid = int(doc.get("cliente_id") or cid)
    u = fila("SELECT id, nombre FROM usuarios WHERE id=:c", c=cid)
    if not u:
        return HTMLResponse("Cliente no encontrado", status_code=404)
    corp = fila("SELECT empresa_id FROM iw_corp_clientes WHERE cliente_id=:c", c=cid) or {}
    if not doc:
        doc = {"tipo": request.query_params.get("tipo", "contrato"), "estado": "vigente", "tolerancia": 2, "moneda": "PEN", "igv": 1,
               "renovacion": "manual", "renov_meses": 12, "empresa_id": corp.get("empresa_id") or 0, "padre_id": _int(request.query_params.get("padre"))}
    servicios = datos_ficha(cid)["servicios_corp"]
    marcados = {int(x["servicio_id"]) for x in filas("SELECT servicio_id FROM iw_corp_doc_servicios WHERE documento_id=:d", d=did)} if did else set()
    padres = filas("SELECT id, tipo, numero, titulo FROM iw_corp_documentos WHERE cliente_id=:c AND id<>:d AND tipo IN ('contrato','orden') "
                   "ORDER BY id DESC", c=cid, d=did)
    return _pagina(request, "corp_doc_form.html", titulo=("Editar documento" if did else "Nuevo documento") + f" · {u['nombre']}", doc=doc, did=did,
                   cliente=u, servicios=servicios, marcados=marcados, padres=padres, empresas=empresas(), TIPOS=TIPOS, ESTADOS=ESTADOS, MONEDAS=MONEDAS)


@r.post(BASE + "/cliente/{cid:int}/documentos/nuevo")
@r.post(BASE + "/documentos/{did:int}/editar")
async def doc_guardar(request: Request, cid: int = 0, did: int = 0):
    tablas()
    if did:
        cid = int(valor("SELECT cliente_id FROM iw_corp_documentos WHERE id=:i", i=did) or 0)
        if not cid:
            return _ir(BASE + "/documentos", error="Documento no encontrado")
    f = await request.form()
    volver = (f"{BASE}/documentos/{did}/editar" if did else f"{BASE}/cliente/{cid}/documentos/nuevo")
    try:
        d = _doc_form(f, cid)
        srv_ok = {int(x["id"]) for x in filas("SELECT id FROM tblservicios WHERE idcliente=:c", c=cid)}
        srvs = sorted({_int(x) for x in f.getlist("servicios")} & srv_ok)
        ups = [u for u in f.getlist("archivo") if getattr(u, "filename", "")]
        with engine.begin() as c:
            if did:
                # avisado va primero: MariaDB asigna de izquierda a derecha y debe comparar con el vencimiento anterior
                c.execute(text("UPDATE iw_corp_documentos SET avisado=IF(vence<=>:vence, avisado, 0), " + ", ".join(f"{k}=:{k}" for k in d)
                               + ", actualizado=NOW() WHERE id=:id"), {**d, "id": did})
            else:
                did = c.execute(text("INSERT INTO iw_corp_documentos (cliente_id, creado_por, " + ", ".join(d) + ") VALUES (:c, :op, " +
                                     ", ".join(f":{k}" for k in d) + ")"), {**d, "c": cid, "op": _op(request)}).lastrowid
            c.execute(text("DELETE FROM iw_corp_doc_servicios WHERE documento_id=:d"), {"d": did})
            for s in srvs:
                c.execute(text("INSERT INTO iw_corp_doc_servicios (documento_id, servicio_id) VALUES (:d, :s)"), {"d": did, "s": s})
        clase = f.get("clase") if f.get("clase") in ("firmado", "escaneado", "anexo") else "firmado"
        for up in ups:
            rel, nom = _guardar_archivo(up, f"{cid}/{did}", clase)
            with engine.begin() as c:
                c.execute(text("INSERT INTO iw_corp_doc_archivos (documento_id, clase, archivo, nombre, subido_por) VALUES (:d, :k, :a, :n, :o)"),
                          {"d": did, "k": clase, "a": rel, "n": nom, "o": _op(request)})
        # si quedó sin marcar como corporativo, se marca: un documento corporativo implica cliente corporativo
        with engine.begin() as c:
            c.execute(text("INSERT INTO iw_corp_clientes (cliente_id, activo, responsable_id, empresa_id, creado_por) VALUES (:c, 1, :o, :e, :o) "
                           "ON DUPLICATE KEY UPDATE activo=1"), {"c": cid, "o": _op(request), "e": d["empresa_id"]})
        _log(cid, _op(request), f"Documento corporativo {TIPOS[d['tipo']]} {d['numero'] or d['titulo']} " + ("editado" if "editar" in volver else "registrado")
             + (f" con {len(ups)} archivo(s)" if ups else ""))
    except ValueError as e:
        return _ir(volver, error=str(e))
    return _ir(_ficha(cid) + "&sub=documentos", ok="Documento guardado")


@r.post(BASE + "/documentos/{did:int}/archivo")
async def doc_archivo_subir(request: Request, did: int):
    tablas()
    cid = int(valor("SELECT cliente_id FROM iw_corp_documentos WHERE id=:i", i=did) or 0)
    if not cid:
        return _ir(BASE + "/documentos", error="Documento no encontrado")
    f = await request.form()
    clase = f.get("clase") if f.get("clase") in ("firmado", "escaneado", "anexo") else "firmado"
    try:
        ups = [u for u in f.getlist("archivo") if getattr(u, "filename", "")]
        if not ups:
            raise ValueError("Elige el archivo (PDF o foto)")
        for up in ups:
            rel, nom = _guardar_archivo(up, f"{cid}/{did}", clase)
            with engine.begin() as c:
                c.execute(text("INSERT INTO iw_corp_doc_archivos (documento_id, clase, archivo, nombre, subido_por) VALUES (:d, :k, :a, :n, :o)"),
                          {"d": did, "k": clase, "a": rel, "n": nom, "o": _op(request)})
            if clase == "firmado":  # al subir el firmado, el documento por firmar pasa a vigente
                with engine.begin() as c:
                    c.execute(text("UPDATE iw_corp_documentos SET estado='vigente', fecha_firma=COALESCE(fecha_firma, CURDATE()) "
                                   "WHERE id=:d AND estado='por_firmar'"), {"d": did})
        _log(cid, _op(request), f"Archivo(s) subido(s) al documento corporativo ID {did}")
    except ValueError as e:
        return _ir(_ficha(cid) + "&sub=documentos", error=str(e))
    return _ir(_ficha(cid) + "&sub=documentos", ok="Archivo subido")


@r.get(BASE + "/archivos/{aid:int}")
def doc_archivo_ver(request: Request, aid: int):
    tablas()
    a = fila("SELECT archivo, nombre FROM iw_corp_doc_archivos WHERE id=:i", i=aid)
    if not a:
        return HTMLResponse("Archivo no encontrado", status_code=404)
    return _servir(a["archivo"], a["nombre"])


@r.post(BASE + "/archivos/{aid:int}/eliminar")
def doc_archivo_eliminar(request: Request, aid: int):
    tablas()
    a = fila("SELECT a.*, d.cliente_id FROM iw_corp_doc_archivos a JOIN iw_corp_documentos d ON d.id=a.documento_id WHERE a.id=:i", i=aid)
    if not a:
        return _ir(BASE + "/documentos", error="Archivo no encontrado")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_corp_doc_archivos WHERE id=:i"), {"i": aid})
    _borrar_archivo(a["archivo"])
    _log(int(a["cliente_id"]), _op(request), f"Archivo eliminado del documento corporativo ID {a['documento_id']}: {a['nombre']}")
    return _ir(_ficha(int(a["cliente_id"])) + "&sub=documentos", ok="Archivo eliminado")


@r.post(BASE + "/documentos/{did:int}/estado")
async def doc_estado(request: Request, did: int):
    """Anular, terminar o renovar un documento (no se borra: queda en el historial)."""
    tablas()
    d = fila("SELECT * FROM iw_corp_documentos WHERE id=:i", i=did)
    if not d:
        return _ir(BASE + "/documentos", error="Documento no encontrado")
    f = await request.form()
    acc = f.get("accion")
    cid = int(d["cliente_id"])
    with engine.begin() as c:
        if acc in ("anulado", "terminado", "vigente"):
            c.execute(text("UPDATE iw_corp_documentos SET estado=:e, actualizado=NOW() WHERE id=:i"), {"e": acc, "i": did})
            txt = {"anulado": "anulado", "terminado": "terminado", "vigente": "reactivado"}[acc]
        elif acc == "renovar":
            meses = max(1, _int(f.get("meses"), int(d["renov_meses"] or 12)))
            base = d["vence"] or date.today()
            nuevo = sumar_meses(base, meses)
            c.execute(text("UPDATE iw_corp_documentos SET vence=:v, meses=meses+:m, estado='renovado', avisado=0, actualizado=NOW(), "
                           "notas=CONCAT(COALESCE(notas,''), :n) WHERE id=:i"),
                      {"v": nuevo, "m": meses, "i": did, "n": f"\nRenovado {meses} meses el {date.today():%d/%m/%Y} (vencía {base:%d/%m/%Y})."})
            txt = f"renovado hasta {nuevo:%d/%m/%Y}"
        else:
            return _ir(_ficha(cid) + "&sub=documentos", error="Acción no válida")
    _log(cid, _op(request), f"Documento corporativo {d['numero'] or d['titulo']} {txt}")
    return _ir(_ficha(cid) + "&sub=documentos", ok=f"Documento {txt}")


@r.post(BASE + "/documentos/{did:int}/eliminar")
def doc_eliminar(request: Request, did: int):
    tablas()
    d = fila("SELECT * FROM iw_corp_documentos WHERE id=:i", i=did)
    if not d:
        return _ir(BASE + "/documentos", error="Documento no encontrado")
    arch = filas("SELECT archivo FROM iw_corp_doc_archivos WHERE documento_id=:d", d=did)
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_corp_doc_archivos WHERE documento_id=:d"), {"d": did})
        c.execute(text("DELETE FROM iw_corp_doc_servicios WHERE documento_id=:d"), {"d": did})
        c.execute(text("DELETE FROM iw_corp_contratos WHERE documento_id=:d"), {"d": did})
        c.execute(text("DELETE FROM iw_corp_actas WHERE documento_id=:d"), {"d": did})
        c.execute(text("UPDATE iw_corp_documentos SET padre_id=0 WHERE padre_id=:d"), {"d": did})
        c.execute(text("DELETE FROM iw_corp_documentos WHERE id=:d"), {"d": did})
    for a in arch:
        _borrar_archivo(a["archivo"])
    _log(int(d["cliente_id"]), _op(request), f"Documento corporativo eliminado: {TIPOS.get(d['tipo'], d['tipo'])} {d['numero'] or d['titulo']}")
    return _ir(_ficha(int(d["cliente_id"])) + "&sub=documentos", ok="Documento eliminado")


# ---------------------------------------------------------------- empresas del grupo
@r.get(BASE + "/empresas", response_class=HTMLResponse)
def empresas_pag(request: Request):
    tablas()
    emp = [dict(e) for e in empresas(False)]
    cuentas = {}
    for x in filas("SELECT * FROM iw_rrhh_empresa_cuentas ORDER BY orden, id"):
        cuentas.setdefault(int(x["empresa_id"]), []).append(x)
    from . import contratos as ct
    for e in emp:
        e["cuentas"] = cuentas.get(int(e["id"]), [])
        e["fir"] = ct._empresa(int(e["id"]))
    return _pagina(request, "corp_empresas.html", titulo="Empresas del grupo", emp=emp, editar=puede(request, "empresas/editar"),
                   TIPOS_CUENTA=TIPOS_CUENTA, MONEDAS=MONEDAS, FACTURA_MODO=FACTURA_MODO)


def _ir_emp(eid: int, ok="", error=""):
    """Vuelve a Empresas del grupo, a la tarjeta de la empresa."""
    q = ("?ok=" + quote(ok)) if ok else ("?error=" + quote(error)) if error else ""
    return RedirectResponse(f"{BASE}/empresas{q}#emp-{eid}", status_code=303)


@r.post(BASE + "/empresas/{eid:int}")
async def empresa_datos(request: Request, eid: int):
    tablas()
    if not valor("SELECT id FROM iw_rrhh_empresas WHERE id=:i", i=eid):
        return _ir_emp(eid, error="Empresa no encontrada")
    f = await request.form()
    d = {"direccion": _txt(f.get("direccion"), 200), "telefonos": _txt(f.get("telefonos"), 150), "correos": _txt(f.get("correos"), 250),
         "web": _txt(f.get("web"), 120), "factura_modo": "sunat" if f.get("factura_modo") == "sunat" else "inventa",
         "serie_proforma": "".join(ch for ch in str(f.get("serie_proforma") or "PRF").upper() if ch.isalnum())[:10] or "PRF"}
    if f.get("nombre_corto") is not None:
        d["nombre_corto"] = _txt(f.get("nombre_corto"), 60)
    for k, n in (("firma", 150), ("firma_dni", 20), ("firma_cargo", 100)):
        if f.get(k) is not None:
            d[k] = _txt(f.get(k), n)
    try:
        up = f.get("logo")
        if getattr(up, "filename", ""):
            ext = os.path.splitext(up.filename)[1].lower()
            if ext not in (".png", ".jpg", ".jpeg", ".webp"):
                raise ValueError("El logo debe ser PNG, JPG o WEBP")
            rel, _n = _guardar_archivo(up, f"empresas/{eid}", "logo")
            _borrar_archivo(valor("SELECT logo FROM iw_rrhh_empresas WHERE id=:i", i=eid) or "")
            d["logo"] = rel
        with engine.begin() as c:
            c.execute(text("UPDATE iw_rrhh_empresas SET " + ", ".join(f"{k}=:{k}" for k in d) + " WHERE id=:id"), {**d, "id": eid})
    except ValueError as e:
        return _ir_emp(eid, error=str(e))
    _log(0, _op(request), f"Empresa del grupo ID {eid}: datos de contacto actualizados")
    return _ir_emp(eid, ok="Datos de la empresa guardados")


@r.get(BASE + "/empresas/{eid:int}/logo")
def empresa_logo(eid: int):
    tablas()
    rel = valor("SELECT logo FROM iw_rrhh_empresas WHERE id=:i", i=eid) or ""
    return _servir(rel, "logo" + os.path.splitext(rel)[1]) if rel else HTMLResponse("Sin logo", status_code=404)


@r.post(BASE + "/empresas/{eid:int}/cuentas")
@r.post(BASE + "/empresas/{eid:int}/cuentas/{kid:int}")
async def cuenta_guardar(request: Request, eid: int, kid: int = 0):
    tablas()
    f = await request.form()
    d = {"banco": _txt(f.get("banco"), 60), "tipo": f.get("tipo") if f.get("tipo") in TIPOS_CUENTA else "corriente",
         "moneda": "USD" if f.get("moneda") == "USD" else "PEN", "numero": _txt(f.get("numero"), 40),
         "cci": "".join(ch for ch in str(f.get("cci") or "") if ch.isdigit())[:30], "en_proforma": 1 if f.get("en_proforma") else 0,
         "orden": _int(f.get("orden")), "activa": 0 if f.get("inactiva") else 1}
    if not d["banco"] or not (d["numero"] or d["cci"]):
        return _ir_emp(eid, error="Escribe el banco y el número de cuenta o CCI")
    if d["cci"] and len(d["cci"]) != 20:
        return _ir_emp(eid, error="El CCI debe tener 20 dígitos")
    with engine.begin() as c:
        if kid:
            c.execute(text("UPDATE iw_rrhh_empresa_cuentas SET " + ", ".join(f"{k}=:{k}" for k in d) + " WHERE id=:id AND empresa_id=:e"),
                      {**d, "id": kid, "e": eid})
        else:
            c.execute(text("INSERT INTO iw_rrhh_empresa_cuentas (empresa_id, " + ", ".join(d) + ") VALUES (:e, " + ", ".join(f":{k}" for k in d) + ")"),
                      {**d, "e": eid})
    return _ir_emp(eid, ok="Cuenta guardada")


@r.post(BASE + "/empresas/{eid:int}/cuentas/{kid:int}/eliminar")
def cuenta_eliminar(request: Request, eid: int, kid: int):
    tablas()
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_rrhh_empresa_cuentas WHERE id=:i AND empresa_id=:e"), {"i": kid, "e": eid})
    return _ir_emp(eid, ok="Cuenta eliminada")


def cuentas_empresa(eid: int, solo_proforma=True) -> list[dict]:
    tablas()
    return filas("SELECT * FROM iw_rrhh_empresa_cuentas WHERE empresa_id=:e AND activa=1" + (" AND en_proforma=1" if solo_proforma else "")
                 + " ORDER BY orden, id", e=eid)


# ---------------------------------------------------------------- alertas (campana) y aviso por correo
def alertas(op) -> list[dict]:
    """Bloque «Corporativo» de la campana de alertas (alertas.py)."""
    from . import acceso
    if not (acceso.es_libre(op) or acceso.puede_permiso(op, "corporativo/clientes/menu")):
        return []
    res = resumen()
    out = []
    if res["vencidos"]:
        out.append(("rojo", "fa-file-contract", f"{len(res['vencidos'])} documentos corporativos vencidos",
                    ", ".join(f"{d['cliente']} ({d['vence']:%d/%m/%Y})" for d in res["vencidos"][:4]), BASE + "/documentos?sit=vencido"))
    if res["por_vencer"]:
        out.append(("ambar", "fa-file-signature", f"{len(res['por_vencer'])} documentos corporativos vencen en {AVISOS[0]} días",
                    ", ".join(f"{d['cliente']} ({d['vence']:%d/%m/%Y})" for d in res["por_vencer"][:4]), BASE + "/documentos?sit=por_vencer"))
    if res["por_firmar"]:
        out.append(("azul", "fa-pen-nib", f"{len(res['por_firmar'])} documentos corporativos por firmar",
                    ", ".join(d["cliente"] or "" for d in res["por_firmar"][:4]), BASE + "/documentos?sit=por_firmar"))
    return out


def avisar_vencimientos(hoy: date | None = None) -> int:
    """Una vez al día: a los 90, 60 y 30 días del vencimiento, correo al responsable del cliente (y al correo de la empresa en Ajustes).
    Se encola en «mail» como los demás correos: sale solo si el envío real está encendido en Ajustes › Servidor de correo."""
    tablas()
    hoy = hoy or date.today()
    n = 0
    remitente = valor("SELECT value FROM tblconfiguration WHERE setting='correo_factura'") or ""
    for d in documentos(hoy=hoy):
        if d["sit"] not in ("vigente", "renovado", "por_vencer") or d["dias"] is None:
            continue
        hito = min((h for h in AVISOS if d["dias"] <= h), default=None)  # el hito más cercano: 52 días → aviso de 60
        if hito is None or int(d["avisado"] or 0) and int(d["avisado"]) <= hito:
            continue
        resp = fila("SELECT l.correo, l.nombre FROM iw_corp_clientes c JOIN login l ON l.id=c.responsable_id WHERE c.cliente_id=:c",
                    c=d["cliente_id"]) or {}
        destinos = [x for x in {(resp.get("correo") or "").strip(), remitente.strip()} if "@" in x]
        if destinos:
            cuerpo = (f"<p>El documento <b>{TIPOS.get(d['tipo'])} {d['numero'] or d['titulo']}</b> del cliente <b>{d['cliente']}</b> "
                      f"vence el <b>{d['vence']:%d/%m/%Y}</b> (en {d['dias']} días).</p>"
                      f"<p>Renovación: {'automática' if d['renovacion'] == 'auto' else 'manual'}. Revisa la ficha del cliente, pestaña Corporativo.</p>")
            with engine.begin() as c:
                c.execute(text("INSERT INTO mail (userid, asunto, cuerpo, adjunto, enviado, estado, mailremitente, maildestino, log, pdfpayu, facturaid) "
                               "VALUES (:u, :a, :b, '', NOW(), 'pendiente', :r, :d, 'En cola (aviso de vencimiento corporativo)', '', 0)"),
                          {"u": d["cliente_id"], "a": f"Vence en {d['dias']} días: {d['cliente']}"[:50],
                           "b": cuerpo, "r": remitente[:150], "d": ",".join(destinos)[:150]})
            n += 1
        with engine.begin() as c:
            c.execute(text("UPDATE iw_corp_documentos SET avisado=:h WHERE id=:i"), {"h": hito, "i": d["id"]})
    return n


def _bucle():
    time.sleep(90)
    ultimo = None
    while True:
        try:
            hoy = date.today()
            if ultimo != hoy and datetime.now().hour >= 8:
                avisar_vencimientos(hoy)
                ultimo = hoy
        except Exception:  # noqa: BLE001  (se reintenta en la siguiente vuelta)
            pass
        time.sleep(600)


def iniciar():
    threading.Thread(target=_bucle, name="iw-corporativo-avisos", daemon=True).start()
