"""ERP › Proformas (Julio 20/12/2026), fase 2 de servicios corporativos.

- Las hacen el jefe de ventas, el coordinador y el admin. Cada uno ve solo las suyas; el admin (y quien tenga
  crm/proformas/todas) ve todas. Quien la hace queda como responsable de la venta.
- Pueden ser para un cliente corporativo, para un prospecto (aún no es cliente) o para un trabajo ajeno al ISP.
- Sale a nombre de una empresa del grupo (varios RUC): razón social, dirección, teléfonos, correos, logo y cuentas
  bancarias se jalan de Corporativo › Empresas del grupo. Numeración propia por empresa y año: PRF-2027-0001.
- Ítems mensuales (precio por mes × meses) y pagos únicos; precios con o sin IGV; soles o dólares.
- PDF con el modelo corporativo (Chromium, como las facturas).

No emite comprobantes ni toca SUNAT: la factura FI01 se hará en otra fase.
"""
import base64
import os
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import text

from . import corporativo as corp
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/erp/proformas"
ESTADOS = {"borrador": "Borrador", "enviada": "Enviada", "aceptada": "Aceptada", "rechazada": "Rechazada", "anulada": "Anulada"}
TIPOS = {"servicio": "Servicio de Inventa ISP", "trabajo": "Trabajo aparte (no ISP)"}
CLASES = {"mensual": "Mensual", "unico": "Pago único"}
IGV = Decimal("0.18")
LOGO_DEFECTO = os.path.join(os.path.dirname(__file__), "static", "images", "logofactura.png")


@una_vez
def tablas():
    corp.tablas()
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_proformas (id INT AUTO_INCREMENT PRIMARY KEY, empresa_id INT NOT NULL DEFAULT 0, "
            "numero VARCHAR(30) NOT NULL DEFAULT '', anio INT NOT NULL DEFAULT 0, correlativo INT NOT NULL DEFAULT 0, "
            "tipo VARCHAR(10) NOT NULL DEFAULT 'servicio', titulo VARCHAR(80) NOT NULL DEFAULT '', cliente_id INT NOT NULL DEFAULT 0, "
            "cli_razon VARCHAR(180) NOT NULL DEFAULT '', cli_ruc VARCHAR(11) NOT NULL DEFAULT '', cli_atencion VARCHAR(150) NOT NULL DEFAULT '', "
            "cli_correo VARCHAR(150) NOT NULL DEFAULT '', cli_telefono VARCHAR(60) NOT NULL DEFAULT '', cli_direccion VARCHAR(200) NOT NULL DEFAULT '', "
            "fecha DATE NULL, validez INT NOT NULL DEFAULT 15, moneda CHAR(3) NOT NULL DEFAULT 'PEN', precios_igv TINYINT NOT NULL DEFAULT 0, "
            "permanencia INT NOT NULL DEFAULT 0, plazo_instalacion INT NOT NULL DEFAULT 0, ancho_banda VARCHAR(40) NOT NULL DEFAULT '', "
            "referencia VARCHAR(150) NOT NULL DEFAULT '', terminos TEXT, notas TEXT, estado VARCHAR(12) NOT NULL DEFAULT 'borrador', "
            "mensual DECIMAL(12,2) NOT NULL DEFAULT 0, subtotal DECIMAL(12,2) NOT NULL DEFAULT 0, igv DECIMAL(12,2) NOT NULL DEFAULT 0, "
            "total DECIMAL(12,2) NOT NULL DEFAULT 0, creado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "actualizado DATETIME NULL, enviada DATETIME NULL, respondida DATETIME NULL, "
            "KEY k_e (empresa_id, anio), KEY k_c (cliente_id), KEY k_o (creado_por)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_proforma_items (id INT AUTO_INCREMENT PRIMARY KEY, proforma_id INT NOT NULL, "
            "orden INT NOT NULL DEFAULT 0, clase VARCHAR(8) NOT NULL DEFAULT 'mensual', descripcion VARCHAR(200) NOT NULL DEFAULT '', "
            "detalle VARCHAR(300) NOT NULL DEFAULT '', cantidad DECIMAL(10,2) NOT NULL DEFAULT 1, precio DECIMAL(12,2) NOT NULL DEFAULT 0, "
            "KEY k_p (proforma_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("ALTER TABLE iw_corp_proforma_items MODIFY detalle VARCHAR(1000) NOT NULL DEFAULT ''"))  # varias líneas
        c.execute(text("ALTER TABLE mail ADD COLUMN IF NOT EXISTS cc VARCHAR(400) NOT NULL DEFAULT ''"))  # copia (CC) del correo


# ---------------------------------------------------------------- utilidades
def _op(request) -> dict:
    return getattr(request.state, "op", None) or {}


def cartera_ajena(request, cid: int) -> str:
    """Julio 20/12: un corporativo está en la cartera de su responsable; los demás (que no son admin ni ven todas)
    pueden verlo pero no hacerle proformas. Devuelve el nombre del dueño si es ajeno, o ''."""
    if not cid or ve_todas(request):
        return ""
    r = fila("SELECT c.responsable_id, COALESCE(NULLIF(l.nombre,''), l.username) n FROM iw_corp_clientes c LEFT JOIN login l ON l.id=c.responsable_id "
             "WHERE c.cliente_id=:c AND c.activo=1", c=cid)
    if not r or not int(r["responsable_id"] or 0) or int(r["responsable_id"]) == int(_op(request).get("id") or 0):
        return ""
    return r["n"] or "otro responsable"


def ve_todas(request) -> bool:
    from . import acceso
    op = _op(request)
    return acceso.es_libre(op) or acceso.puede_permiso(op, "crm/proformas/todas")


def _puede_ver(request, p) -> bool:
    return bool(p) and (ve_todas(request) or int(p["creado_por"] or 0) == int(_op(request).get("id") or 0))


def _d(v) -> Decimal:
    try:
        return Decimal(str(v or "0").replace(",", "").replace("S/", "").replace("$", "").strip() or "0")
    except Exception:  # noqa: BLE001
        return Decimal("0")


def _r2(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calcular(items: list[dict], precios_igv: bool) -> dict:
    """Totales de la proforma. Mensual = suma de precios mensuales (lo que se factura cada mes, sin IGV)."""
    base = sum((_d(i["cantidad"]) * _d(i["precio"]) for i in items), Decimal("0"))
    mensual = sum((_d(i["precio"]) for i in items if i["clase"] == "mensual"), Decimal("0"))
    if precios_igv:
        sub = _r2(base / (1 + IGV))
        mensual = _r2(mensual / (1 + IGV))
        return {"subtotal": sub, "igv": _r2(base) - sub, "total": _r2(base), "mensual": mensual}
    sub = _r2(base)
    igv = _r2(sub * IGV)
    return {"subtotal": sub, "igv": igv, "total": sub + igv, "mensual": _r2(mensual)}


def terminos_defecto(plazo: int, permanencia: int, moneda: str, tipo: str) -> str:
    mon = "soles" if moneda == "PEN" else "dólares americanos"
    if tipo == "trabajo":
        return "\n".join([
            f"Plazo de ejecución: {plazo or 'por coordinar'}{' días calendario' if plazo else ''} desde la aceptación de la proforma.",
            "Forma de pago: 50 % al aceptar y 50 % a la entrega, salvo acuerdo distinto.",
            f"Precios en {mon}.",
            "Materiales y alcance según lo descrito en esta proforma; cambios se cotizan aparte."])
    return "\n".join([
        f"Instalación en {plazo or 7} días calendario después de recibida la orden de compra o el contrato firmado.",
        f"Contrato con permanencia de {permanencia} meses desde la activación." if permanencia else "Sin plazo de permanencia.",
        "Facturación mensual adelantada; pago a 30 días de emitida la factura.",
        "Con 2 facturas vencidas el servicio puede suspenderse, previo aviso.",
        "Garantía de 100 % del ancho de banda contratado; soporte 24/7.",
        f"Precios en {mon}."])


def _lineas(v, n=1000) -> str:
    """Texto con saltos de línea (sin espacios de más ni líneas vacías al final)."""
    out = [" ".join(x.split()) for x in str(v or "").replace("\r", "").split("\n")]
    return "\n".join(out).strip("\n")[:n]


def _items_form(f) -> list[dict]:
    out = []
    for cl, de, dt, ca, pr in zip(f.getlist("it_clase"), f.getlist("it_desc"), f.getlist("it_det"), f.getlist("it_cant"), f.getlist("it_precio")):
        de = corp._txt(de, 200)
        if not de:
            continue
        out.append({"clase": cl if cl in CLASES else "mensual", "descripcion": de, "detalle": _lineas(dt, 1000),
                    "cantidad": max(_d(ca), Decimal("0")), "precio": _r2(_d(pr))})
    return out


def _datos_cliente(cid: int) -> dict:
    """Datos del cliente corporativo para prellenar la proforma (contacto que recibe facturas primero)."""
    u = fila("SELECT u.id, u.nombre, u.cedula, u.correo, u.telefono, u.movil, u.direccion_principal FROM usuarios u WHERE u.id=:c", c=cid)
    if not u:
        return {}
    cc = fila("SELECT * FROM iw_corp_clientes WHERE cliente_id=:c", c=cid) or {}
    k = fila("SELECT * FROM iw_corp_contactos WHERE cliente_id=:c AND activo=1 ORDER BY recibe_facturas DESC, id LIMIT 1", c=cid) or {}
    ruc = cc.get("ruc") or (u["cedula"] if len(str(u["cedula"] or "")) == 11 else "")
    aten = " · ".join(x for x in (k.get("nombre"), k.get("cargo")) if x)
    return {"cli_razon": cc.get("razon_social") or u["nombre"] or "", "cli_ruc": ruc or "", "cli_atencion": aten,
            "cli_correo": k.get("correo") or u["correo"] or "", "cli_telefono": k.get("celular") or k.get("telefono") or u["movil"] or u["telefono"] or "",
            "cli_direccion": u["direccion_principal"] or "", "empresa_id": int(cc.get("empresa_id") or 0)}


def _lista_clientes() -> list[dict]:
    return filas("SELECT c.cliente_id id, COALESCE(NULLIF(c.razon_social,''), u.nombre) nombre FROM iw_corp_clientes c "
                 "JOIN usuarios u ON u.id=c.cliente_id WHERE c.activo=1 ORDER BY nombre")


def situacion(p: dict, hoy: date | None = None) -> tuple[str, str]:
    hoy = hoy or date.today()
    est = p.get("estado") or "borrador"
    if est in ("borrador", "enviada") and p.get("fecha") and p["fecha"] + timedelta(days=int(p.get("validez") or 0)) < hoy:
        return "vencida", "Vencida"
    return est, ESTADOS.get(est, est)


def _logo_data(emp: dict | None) -> str:
    """Logo como data: URI (Chromium imprime sin sesión, no puede pedir rutas protegidas)."""
    ruta = LOGO_DEFECTO
    rel = (emp or {}).get("logo") or ""
    if rel:
        q = os.path.realpath(os.path.join(corp.ARCHIVOS, rel))
        if q.startswith(os.path.realpath(corp.ARCHIVOS) + os.sep) and os.path.isfile(q):
            ruta = q
    try:
        with open(ruta, "rb") as fh:
            ext = os.path.splitext(ruta)[1].lower().lstrip(".").replace("jpg", "jpeg")
            return f"data:image/{ext};base64," + base64.b64encode(fh.read()).decode()
    except OSError:
        return ""


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), base=BASE, **ctx)


# ---------------------------------------------------------------- lista
@r.get(BASE, response_class=HTMLResponse)
def lista(request: Request, estado: str = "", q: str = "", mes: str = "", resp: int = 0):
    tablas()
    todas = ve_todas(request)
    w, p = ["1=1"], {}
    if not todas:
        w.append("p.creado_por=:yo")
        p["yo"] = int(_op(request).get("id") or 0)
    elif resp:
        w.append("p.creado_por=:resp")
        p["resp"] = resp
    if estado in ESTADOS:
        w.append("p.estado=:est")
        p["est"] = estado
    if mes and len(mes) == 7:
        w.append("DATE_FORMAT(p.fecha,'%Y-%m')=:mes")
        p["mes"] = mes
    if q.strip():
        w.append("(p.numero LIKE :q OR p.cli_razon LIKE :q OR p.cli_ruc LIKE :q OR p.titulo LIKE :q)")
        p["q"] = f"%{q.strip()}%"
    rows = [dict(x) for x in filas(
        "SELECT p.*, l.nombre responsable, e.nombre_corto emp_corto, e.razon_social emp_razon FROM iw_corp_proformas p "
        "LEFT JOIN login l ON l.id=p.creado_por LEFT JOIN iw_rrhh_empresas e ON e.id=p.empresa_id "
        f"WHERE {' AND '.join(w)} ORDER BY p.id DESC LIMIT 500", **p)]
    if estado == "vencida":
        rows = [x for x in rows if situacion(x)[0] == "vencida"]
    for x in rows:
        x["sit"], x["sit_txt"] = situacion(x)
    tot = {"n": len(rows), "aceptadas": sum(1 for x in rows if x["estado"] == "aceptada"),
           "abiertas": sum(1 for x in rows if x["sit"] in ("borrador", "enviada")),
           "pen": sum(x["total"] for x in rows if x["estado"] == "aceptada" and x["moneda"] == "PEN"),
           "usd": sum(x["total"] for x in rows if x["estado"] == "aceptada" and x["moneda"] == "USD")}
    resps = filas("SELECT DISTINCT l.id, l.nombre FROM iw_corp_proformas p JOIN login l ON l.id=p.creado_por ORDER BY l.nombre") if todas else []
    return _pagina(request, "proformas.html", titulo="Proformas", lista=rows, tot=tot, total_filas=len(rows), todas=todas, resps=resps,
                   f={"estado": estado, "q": q, "mes": mes, "resp": resp}, ESTADOS=ESTADOS, TIPOS=TIPOS)


# ---------------------------------------------------------------- cliente de la proforma (Julio 20/12: toda proforma va a un cliente registrado)
@r.get(BASE + "/clientes.json")
def clientes_json(request: Request, q: str = ""):
    """Buscador de clientes (todos los de Clientes; los corporativos primero)."""
    from fastapi.responses import JSONResponse
    q = (q or "").strip()
    if len(q) < 2:
        return JSONResponse([])
    dig = "".join(ch for ch in q if ch.isdigit())
    filtro = "u.nombre LIKE :t OR c.razon_social LIKE :t" + (" OR u.cedula LIKE :d OR u.id=:i" if dig else "")
    rs = filas("SELECT u.id, COALESCE(NULLIF(c.razon_social,''), u.nombre) nombre, u.cedula, u.estado, (c.cliente_id IS NOT NULL AND c.activo=1) corp, "
               "IF(c.activo=1, c.responsable_id, 0) resp, COALESCE(NULLIF(l.nombre,''), l.username) resp_n "
               "FROM usuarios u LEFT JOIN iw_corp_clientes c ON c.cliente_id=u.id LEFT JOIN login l ON l.id=c.responsable_id WHERE " + filtro +
               " ORDER BY corp DESC, (u.estado='ACTIVO') DESC, nombre LIMIT 15", t=f"%{q}%", d=f"{dig}%", i=int(dig or 0))
    yo, todas = int(_op(request).get("id") or 0), ve_todas(request)
    return JSONResponse([{"id": int(x["id"]), "nombre": x["nombre"], "doc": x["cedula"] or "", "estado": x["estado"] or "",
                         "corp": bool(x["corp"]), "cartera": x["resp_n"] or "" if x["corp"] and x["resp"] else "",
                         "ajeno": bool(x["corp"] and x["resp"] and int(x["resp"]) != yo and not todas)} for x in rs])


@r.get(BASE + "/cliente.json")
def cliente_json(request: Request, id: int = 0):
    from fastapi.responses import JSONResponse
    dueno = cartera_ajena(request, id)
    if dueno:
        return JSONResponse({"ok": False, "error": f"Está en la cartera de {dueno}"})
    d = _datos_cliente(id)
    return JSONResponse({"ok": bool(d), "id": id, **d})


def crear_cliente(doc: str, nombre: str, correo: str, telefono: str, direccion: str, op: int, origen: str = "Proformas",
                  empresa_id: int = 0) -> tuple[int, bool]:
    """Registra un cliente sin servicio (o devuelve el que ya tiene ese DNI/RUC). Devuelve (id, ya_existia)."""
    from . import crud
    from .clientes import _azar
    doc = "".join(ch for ch in str(doc or "") if ch.isdigit())
    if doc:
        cid = valor("SELECT id FROM usuarios WHERE cedula=:d ORDER BY (estado='ACTIVO') DESC, id LIMIT 1", d=doc)
        if cid:
            return int(cid), True
    usuario = {"nombre": nombre[:150], "cedula": doc, "direccion_principal": (direccion or "")[:250], "telefono": "",
               "movil": (telefono or "")[:60], "correo": (correo or "")[:150], "Vendedor": "", "Telefonos": "",
               "origen": origen, "codigo": _azar(6), "estado": "ACTIVO", "pasarela": ""}
    cid = crud.guardar("usuarios", "id", 0, crud.completar("usuarios", usuario))
    crud.guardar("tblavisouser", "id", 0, crud.completar("tblavisouser", {"cliente": cid, "fecha_factura": "0000-00-00"}))
    crud.log(cid, op, f"Cliente registrado desde {origen} ({nombre}), sin servicio")
    marcar_corporativo(int(cid), op, empresa_id)
    return int(cid), False


def marcar_corporativo(cid: int, responsable: int, empresa_id: int = 0):
    """Julio 20/12: el cliente creado desde una proforma queda como corporativo, a cargo de quien hizo la proforma.
    Si ya estaba en corporativos no se toca."""
    corp.tablas()
    u = fila("SELECT nombre, cedula FROM usuarios WHERE id=:c", c=cid)
    if not u:
        return
    ruc = "".join(ch for ch in str(u["cedula"] or "") if ch.isdigit())
    with engine.begin() as c:
        n = c.execute(text("INSERT IGNORE INTO iw_corp_clientes (cliente_id, activo, ruc, razon_social, responsable_id, empresa_id, creado_por) "
                           "VALUES (:c, 1, :ruc, :rs, :r, :e, :r)"),
                      {"c": cid, "ruc": ruc if len(ruc) == 11 else "", "rs": (u["nombre"] or "")[:180], "r": responsable, "e": empresa_id or 0}).rowcount
    if n:
        corp._log(cid, responsable, "Marcado como cliente corporativo (creado desde Proformas)")


@r.post(BASE + "/cliente-nuevo")
async def cliente_nuevo(request: Request):
    from fastapi.responses import JSONResponse
    f = await request.form()
    doc = "".join(ch for ch in str(f.get("doc") or "") if ch.isdigit())
    nombre = corp._txt(f.get("nombre"), 150)
    correo, tel = corp._txt(f.get("correo"), 150), corp._txt(f.get("telefono"), 60)
    if len(doc) not in (8, 11):
        return JSONResponse({"ok": False, "error": "Escribe un DNI de 8 o un RUC de 11 dígitos"})
    if not nombre or not correo or "@" not in correo or not tel:
        return JSONResponse({"ok": False, "error": "Completa nombre o razón social, un correo válido y el teléfono"})
    ya = valor("SELECT id FROM usuarios WHERE cedula=:d ORDER BY (estado='ACTIVO') DESC, id LIMIT 1", d=doc)
    dueno = cartera_ajena(request, int(ya or 0))
    if dueno:
        return JSONResponse({"ok": False, "error": f"Ese DNI/RUC ya es cliente corporativo en la cartera de {dueno}: no puedes hacerle proformas"})
    cid, existia = crear_cliente(doc, nombre, correo, tel, corp._txt(f.get("direccion"), 250), int(_op(request).get("id") or 0),
                                 empresa_id=corp._int(f.get("empresa_id")))
    return JSONResponse({"ok": True, "id": cid, "existia": existia, "nombre": nombre, **_datos_cliente(cid)})


def ligar_proformas_sin_cliente() -> list[int]:
    """Una vez (Julio 20/12): las proformas guardadas sin cliente se ligan al cliente con ese DNI/RUC, o se le crea uno."""
    tablas()
    if valor("SELECT valor FROM iw_ajustes WHERE clave='mig_proformas_cliente'"):
        return []
    hechos = []
    for p in filas("SELECT id, cli_ruc, cli_razon, cli_correo, cli_telefono, cli_direccion, creado_por, empresa_id FROM iw_corp_proformas "
                   "WHERE cliente_id=0 AND cli_ruc<>'' AND cli_razon<>''"):
        cid, _ = crear_cliente(p["cli_ruc"], p["cli_razon"], p["cli_correo"], p["cli_telefono"], p["cli_direccion"], int(p["creado_por"] or 0),
                               empresa_id=int(p["empresa_id"] or 0))
        with engine.begin() as c:
            c.execute(text("UPDATE iw_corp_proformas SET cliente_id=:c WHERE id=:i"), {"c": cid, "i": p["id"]})
        hechos.append(cid)
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('mig_proformas_cliente', :v)"), {"v": ",".join(map(str, hechos)) or "-"})
    return hechos


def corporativos_de_proformas() -> list[int]:
    """Una vez: los clientes que ya se crearon desde Proformas (origen «Proformas») quedan como corporativos,
    a cargo de quien hizo su primera proforma."""
    tablas()
    if valor("SELECT valor FROM iw_ajustes WHERE clave='mig_proformas_corp'"):
        return []
    hechos = []
    for x in filas("SELECT p.cliente_id cid, MIN(p.id) pid FROM iw_corp_proformas p JOIN usuarios u ON u.id=p.cliente_id "
                   "LEFT JOIN iw_corp_clientes c ON c.cliente_id=p.cliente_id WHERE u.origen='Proformas' AND c.cliente_id IS NULL "
                   "GROUP BY p.cliente_id"):
        p = fila("SELECT creado_por, empresa_id FROM iw_corp_proformas WHERE id=:i", i=x["pid"])
        marcar_corporativo(int(x["cid"]), int(p["creado_por"] or 0), int(p["empresa_id"] or 0))
        hechos.append(int(x["cid"]))
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('mig_proformas_corp', :v)"), {"v": ",".join(map(str, hechos)) or "-"})
    return hechos


@r.get(BASE + "/doc.json")
def doc_json(request: Request, n: str = ""):
    """Lupa junto a RUC/DNI: razón social o nombre y dirección con el proveedor de Ajustes › General › Validación DNI/RUC."""
    from fastapi.responses import JSONResponse
    from . import docid
    return JSONResponse(docid.consultar(n))


# ---------------------------------------------------------------- nueva / editar
def _cambio_cliente(p: dict) -> dict | None:
    """Datos actuales del cliente si el RUC o la razón social ya no son los de la proforma guardada."""
    if not p.get("id") or not p.get("cliente_id"):
        return None
    d = _datos_cliente(int(p["cliente_id"]))
    if not d:
        return None
    igual = lambda k: " ".join(str(d[k] or "").split()).upper() == " ".join(str(p.get(k) or "").split()).upper()  # noqa: E731
    return None if (igual("cli_ruc") or not d["cli_ruc"]) and igual("cli_razon") else {k: d[k] for k in ("cli_ruc", "cli_razon", "cli_direccion")}


def _form(request, p: dict, items: list[dict], error=""):
    emps = corp.empresas()
    return _pagina(request, "proforma_form.html", titulo=(f"Editar proforma {p.get('numero', '')}" if p.get("id") else "Nueva proforma"), p=p, items=items, cambio=_cambio_cliente(p), empresas=emps, clientes=_lista_clientes(), TIPOS=TIPOS,
                   CLASES=CLASES, MONEDAS=corp.MONEDAS, ESTADOS=ESTADOS, err=error, hoy=date.today().isoformat())


@r.get(BASE + "/nueva", response_class=HTMLResponse)
def nueva(request: Request, cliente: int = 0, tipo: str = "servicio"):
    tablas()
    tipo = tipo if tipo in TIPOS else "servicio"
    p = {"id": 0, "tipo": tipo, "titulo": "SERVICIOS CORPORATIVOS" if tipo == "servicio" else "COTIZACIÓN DE TRABAJO", "cliente_id": cliente,
         "fecha": date.today(), "validez": 15, "moneda": "PEN", "precios_igv": 0, "permanencia": 24 if tipo == "servicio" else 0,
         "plazo_instalacion": 7, "ancho_banda": "", "referencia": "", "notas": "", "estado": "borrador", "empresa_id": 0}
    for k in ("cli_razon", "cli_ruc", "cli_atencion", "cli_correo", "cli_telefono", "cli_direccion"):
        p[k] = ""
    aviso = ""
    if cliente and cartera_ajena(request, cliente):
        aviso, cliente, p["cliente_id"] = f"Ese cliente está en la cartera de {cartera_ajena(request, cliente)}: no puedes hacerle proformas", 0, 0
    if cliente:
        p.update(_datos_cliente(cliente))
    if not p["empresa_id"]:
        emps = corp.empresas()
        p["empresa_id"] = int(emps[0]["id"]) if emps else 0
    p["terminos"] = terminos_defecto(p["plazo_instalacion"], p["permanencia"], p["moneda"], tipo)
    items = [{"clase": "mensual" if tipo == "servicio" else "unico", "descripcion": "", "detalle": "",
              "cantidad": p["permanencia"] or 1, "precio": ""}]
    return _form(request, p, items, aviso)


@r.get(BASE + "/{pid:int}/editar", response_class=HTMLResponse)
def editar(request: Request, pid: int):
    tablas()
    p = fila("SELECT * FROM iw_corp_proformas WHERE id=:i", i=pid)
    if not _puede_ver(request, p):
        return corp._ir(BASE, error="Proforma no encontrada")
    return _form(request, dict(p), [dict(x) for x in filas("SELECT * FROM iw_corp_proforma_items WHERE proforma_id=:i ORDER BY orden, id", i=pid)])


def _leer(f) -> tuple[dict, list[dict]]:
    """Datos e ítems del formulario (para guardar o para la vista previa)."""
    tipo = f.get("tipo") if f.get("tipo") in TIPOS else "servicio"
    cid = corp._int(f.get("cliente_id"))
    d = {"empresa_id": corp._int(f.get("empresa_id")), "tipo": tipo, "titulo": corp._txt(f.get("titulo"), 80).upper(),
         "cliente_id": cid, "fecha": corp._fecha(f.get("fecha")) or date.today(), "validez": max(corp._int(f.get("validez"), 15), 0),
         "moneda": f.get("moneda") if f.get("moneda") in corp.MONEDAS else "PEN", "precios_igv": 1 if f.get("precios_igv") else 0,
         "permanencia": max(corp._int(f.get("permanencia")), 0), "plazo_instalacion": max(corp._int(f.get("plazo_instalacion")), 0),
         "ancho_banda": corp._txt(f.get("ancho_banda"), 40), "referencia": corp._txt(f.get("referencia"), 150),
         "terminos": str(f.get("terminos") or "").strip()[:4000], "notas": str(f.get("notas") or "").strip()[:2000]}
    for k, n in (("cli_razon", 180), ("cli_atencion", 150), ("cli_correo", 150), ("cli_telefono", 60), ("cli_direccion", 200)):
        d[k] = corp._txt(f.get(k), n)
    d["cli_ruc"] = "".join(ch for ch in str(f.get("cli_ruc") or "") if ch.isdigit())[:11]
    if cid:  # lo que se deje vacío se completa con los datos del corporativo
        for k, v in _datos_cliente(cid).items():
            if k.startswith("cli_") and not d[k]:
                d[k] = v
    items = _items_form(f)
    return d, items


async def _guardar(request: Request, pid: int):
    tablas()
    f = await request.form()
    if pid:
        prev = fila("SELECT * FROM iw_corp_proformas WHERE id=:i", i=pid)
        if not _puede_ver(request, prev):
            return corp._ir(BASE, error="Proforma no encontrada")
    d, items = _leer(f)
    cid = d["cliente_id"]
    if not d["empresa_id"] or not fila("SELECT id FROM iw_rrhh_empresas WHERE id=:i", i=d["empresa_id"]):
        return _form(request, {**d, "id": pid, "estado": "borrador"}, items, "Elige la empresa del grupo que emite la proforma")
    if not cid or not valor("SELECT id FROM usuarios WHERE id=:i", i=cid):
        return _form(request, {**d, "id": pid, "estado": "borrador"}, items, "Elige el cliente o regístralo con «Cliente nuevo»")
    dueno = cartera_ajena(request, cid)
    if dueno and not (pid and int(prev["cliente_id"] or 0) == cid):
        return _form(request, {**d, "id": pid, "estado": "borrador"}, items, f"Ese cliente está en la cartera de {dueno}: no puedes hacerle proformas")
    if not d["cli_razon"]:
        return _form(request, {**d, "id": pid, "estado": "borrador"}, items, "Falta el nombre o la razón social del cliente")
    if "@" not in d["cli_correo"] or not d["cli_telefono"]:
        return _form(request, {**d, "id": pid, "estado": "borrador"}, items, "Faltan el correo y el teléfono del cliente")
    if not items:
        return _form(request, {**d, "id": pid, "estado": "borrador"}, items, "Agrega al menos un ítem")
    d.update(calcular(items, bool(d["precios_igv"])))
    op = int(_op(request).get("id") or 0)
    with engine.begin() as c:
        if pid:
            prev_emp, prev_anio = int(prev["empresa_id"]), int(prev["anio"])
            if prev_emp != d["empresa_id"] or prev_anio != d["fecha"].year:  # cambió de empresa o de año: nuevo número
                d.update(_numerar(c, d["empresa_id"], d["fecha"].year))
            sets = ", ".join(f"{k}=:{k}" for k in d)
            c.execute(text(f"UPDATE iw_corp_proformas SET {sets}, actualizado=NOW() WHERE id=:pid"), {**d, "pid": pid})
            c.execute(text("DELETE FROM iw_corp_proforma_items WHERE proforma_id=:p"), {"p": pid})
        else:
            d.update(_numerar(c, d["empresa_id"], d["fecha"].year))
            cols = ", ".join(d)
            pid = c.execute(text(f"INSERT INTO iw_corp_proformas ({cols}, creado_por) VALUES ({', '.join(':' + k for k in d)}, :op)"),
                            {**d, "op": op}).lastrowid
        for n, it in enumerate(items):
            c.execute(text("INSERT INTO iw_corp_proforma_items (proforma_id, orden, clase, descripcion, detalle, cantidad, precio) "
                           "VALUES (:p, :o, :clase, :descripcion, :detalle, :cantidad, :precio)"), {**it, "p": pid, "o": n})
    if cid:
        corp._log(cid, op, f"Proforma {d.get('numero') or valor('SELECT numero FROM iw_corp_proformas WHERE id=:i', i=pid)} guardada")
    if f.get("seguir") == "1":  # «Guardar y continuar»: vuelve al formulario
        return corp._ir(f"{BASE}/{pid}/editar", ok="Cambios guardados")
    return corp._ir(f"{BASE}/{pid}", ok="Proforma guardada")


def _numerar(c, eid: int, anio: int) -> dict:
    serie = (c.execute(text("SELECT serie_proforma FROM iw_rrhh_empresas WHERE id=:e"), {"e": eid}).scalar() or "PRF").strip() or "PRF"
    n = int(c.execute(text("SELECT COALESCE(MAX(correlativo),0) FROM iw_corp_proformas WHERE empresa_id=:e AND anio=:a FOR UPDATE"),
                      {"e": eid, "a": anio}).scalar() or 0) + 1
    return {"anio": anio, "correlativo": n, "numero": f"{serie}-{anio}-{n:04d}"}


@r.post(BASE + "/nueva")
async def crear(request: Request):
    return await _guardar(request, 0)


@r.post(BASE + "/{pid:int}/editar")
async def guardar(request: Request, pid: int):
    return await _guardar(request, pid)


# ---------------------------------------------------------------- ver, estado, duplicar, eliminar, PDF
def _cargar(pid: int) -> tuple[dict | None, list[dict], dict | None, list[dict]]:
    p = fila("SELECT p.*, l.nombre responsable FROM iw_corp_proformas p LEFT JOIN login l ON l.id=p.creado_por WHERE p.id=:i", i=pid)
    if not p:
        return None, [], None, []
    p = dict(p)
    p["sit"], p["sit_txt"] = situacion(p)
    p["vence_el"] = p["fecha"] + timedelta(days=int(p["validez"] or 0)) if p["fecha"] else None
    items = [dict(x) for x in filas("SELECT * FROM iw_corp_proforma_items WHERE proforma_id=:i ORDER BY orden, id", i=pid)]
    for it in items:
        it["sub"] = _r2(_d(it["cantidad"]) * _d(it["precio"]))
    emp = fila("SELECT * FROM iw_rrhh_empresas WHERE id=:e", e=p["empresa_id"])
    return p, items, (dict(emp) if emp else None), corp.cuentas_empresa(int(p["empresa_id"])) if emp else []


def _contrato_de(pid: int) -> dict | None:
    from . import contratos
    contratos.tablas()
    return fila("SELECT d.id, d.numero FROM iw_corp_contratos k JOIN iw_corp_documentos d ON d.id=k.documento_id "
                "WHERE k.proforma_id=:p AND d.estado<>'anulado' ORDER BY d.id DESC LIMIT 1", p=pid)


@r.get(BASE + "/{pid:int}", response_class=HTMLResponse)
def ver(request: Request, pid: int):
    tablas()
    p, items, emp, cuentas = _cargar(pid)
    if not _puede_ver(request, p):
        return corp._ir(BASE, error="Proforma no encontrada")
    return _pagina(request, "proforma_ver.html", titulo=f"Proforma {p['numero']}", p=p, items=items, emp=emp, cuentas=cuentas, ESTADOS=ESTADOS, TIPOS=TIPOS,
                   contrato=_contrato_de(pid), ct_editar=corp.puede(request, "documentos/editar"))


def html_pdf(pid: int) -> tuple[dict | None, str]:
    """HTML imprimible de la proforma (lo que se convierte a PDF)."""
    p, items, emp, cuentas = _cargar(pid)
    if not p:
        return None, ""
    return p, _render(p, items, emp, cuentas)


def _render(p, items, emp, cuentas) -> str:
    from .main import plantillas
    return plantillas.get_template("proforma_pdf.html").render(
        p=p, items=items, emp=emp or {}, cuentas=cuentas, logo=_logo_data(emp),
        mensuales=[i for i in items if i["clase"] == "mensual"], unicos=[i for i in items if i["clase"] == "unico"],
        terminos=[x.strip() for x in (p["terminos"] or "").splitlines() if x.strip()],
        sim="S/" if p["moneda"] == "PEN" else "US$", MONEDAS=corp.MONEDAS)


@r.post(BASE + "/vista", response_class=HTMLResponse)
async def vista_previa(request: Request):
    """Vista previa del formulario sin guardar (se abre en otra pestaña)."""
    tablas()
    f = await request.form()
    d, items = _leer(f)
    pid = corp._int(f.get("pid"))
    prev = fila("SELECT * FROM iw_corp_proformas WHERE id=:i", i=pid) if pid else None
    if pid and not _puede_ver(request, prev):
        return HTMLResponse("Proforma no encontrada", status_code=404)
    d.update(calcular(items, bool(d["precios_igv"])))
    emp = fila("SELECT * FROM iw_rrhh_empresas WHERE id=:e", e=d["empresa_id"])
    emp = dict(emp) if emp else None
    serie = ((emp or {}).get("serie_proforma") or "PRF").strip() or "PRF"
    d["numero"] = prev["numero"] if prev else f"{serie}-{d['fecha'].year}-BORRADOR"
    d["responsable"] = valor("SELECT nombre FROM login WHERE id=:i", i=int(prev["creado_por"]) if prev else int(_op(request).get("id") or 0)) or ""
    d["vence_el"] = d["fecha"] + timedelta(days=int(d["validez"] or 0))
    for it in items:
        it["sub"] = _r2(_d(it["cantidad"]) * _d(it["precio"]))
    html = _render(d, items, emp, corp.cuentas_empresa(int(emp["id"])) if emp else [])
    if request.query_params.get("pdf") == "1":  # PDF temporal: no se guarda en ningún lado
        from .pdf import como_pdf
        return como_pdf(None, HTMLResponse(html), f"Proforma {d['numero']} (vista previa)")
    aviso = ('<div style="position:sticky;top:0;background:#fff3cd;color:#7a5a00;font:13px Segoe UI,Arial;padding:8px 14px;'
             'border-bottom:1px solid #f0d58a;z-index:9">Vista previa sin guardar. Cierra esta pestaña y pulsa «Guardar proforma» para conservarla.</div>')
    return HTMLResponse(html.replace("<body>", "<body>" + aviso, 1))


def pdf_bytes(pid: int) -> tuple[str, bytes]:
    """(nombre de archivo, PDF) para adjuntar al correo."""
    from .pdf import html_a_pdf
    p, html = html_pdf(pid)
    if not p:
        raise RuntimeError(f"proforma {pid} no existe")
    return f"Proforma-{p['numero']}.pdf", html_a_pdf(html, f"Proforma {p['numero']}")


@r.get(BASE + "/{pid:int}/pdf")
def pdf(request: Request, pid: int):
    tablas()
    p = fila("SELECT id, creado_por FROM iw_corp_proformas WHERE id=:i", i=pid)
    if not _puede_ver(request, p):
        return HTMLResponse("Proforma no encontrada", status_code=404)
    from .pdf import como_pdf
    p, html = html_pdf(pid)
    return como_pdf(request, HTMLResponse(html), f"Proforma {p['numero']}")


# ---------------------------------------------------------------- correo con la proforma adjunta
def _sim(p) -> str:
    return "S/" if p["moneda"] == "PEN" else "US$"


def _monto(p, x) -> str:
    return f"{_sim(p)} {float(x or 0):,.2f}"


def correo_defecto(p: dict, emp: dict | None) -> dict:
    """Para, asunto y mensaje sugeridos (se pueden cambiar antes de enviar)."""
    dest = [p["cli_correo"]] if p.get("cli_correo") else []
    if p.get("cliente_id"):
        for k in filas("SELECT correo FROM iw_corp_contactos WHERE cliente_id=:c AND activo=1 AND (recibe_facturas=1 OR roles LIKE '%comercial%') "
                       "AND correo<>''", c=p["cliente_id"]):
            if k["correo"] not in dest:
                dest.append(k["correo"])
    nom_emp = (emp or {}).get("nombre_corto") or (emp or {}).get("razon_social") or "Inventa"
    aten = (p.get("cli_atencion") or "").split("·")[0].strip()
    mon = "soles" if p["moneda"] == "PEN" else "dólares"
    lineas = [f"Estimado(a) {aten}," if aten else "Estimados,", "",
              f"Le enviamos la proforma {p['numero']} para {p['cli_razon']}, adjunta en PDF.", ""]
    if float(p.get("mensual") or 0):
        lineas.append(f"Pago mensual: {_monto(p, p['mensual'])} + IGV ({mon})" + (f", con permanencia de {p['permanencia']} meses." if p.get("permanencia") else "."))
    lineas.append(f"Total: {_monto(p, p['total'])} con IGV ({mon}).")
    if p.get("vence_el"):
        lineas.append(f"La proforma es válida hasta el {p['vence_el'].strftime('%d/%m/%Y')}.")
    lineas += ["", "Quedamos atentos a sus comentarios o a su orden de compra.", "", "Saludos cordiales,", p.get("responsable") or "", nom_emp]
    return {"para": ", ".join(dest), "asunto": f"Proforma {p['numero']} - {nom_emp}"[:50], "mensaje": "\n".join(lineas)}


def correo_corto(p: dict, emp: dict | None) -> dict:
    """Plantilla breve para «Enviar» desde la lista o la proforma (datos mínimos de la cotización)."""
    d = correo_defecto(p, emp)
    nom_emp = (emp or {}).get("nombre_corto") or (emp or {}).get("razon_social") or "Inventa"
    aten = (p.get("cli_atencion") or "").split("·")[0].strip()
    vence = p["vence_el"].strftime("%d/%m/%Y") if p.get("vence_el") else ""
    lineas = [f"Estimado(a) {aten}," if aten else "Estimados,", "",
              f"Adjuntamos la cotización {p['numero']} para {p['cli_razon']} por un total de {_monto(p, p['total'])} con IGV"
              + (f", válida hasta el {vence}" if vence else "") + ".", "",
              "Quedamos atentos.", "", "Saludos cordiales,", p.get("responsable") or "", nom_emp]
    return {**d, "cc": "", "mensaje": "\n".join(lineas)}


@r.get(BASE + "/{pid:int}/correo.json")
def correo_json(request: Request, pid: int):
    from fastapi.responses import JSONResponse
    from . import envio_correo
    tablas()
    p, items, emp, cuentas = _cargar(pid)
    if not _puede_ver(request, p):
        return JSONResponse({"ok": False}, status_code=404)
    return JSONResponse({"ok": True, "numero": p["numero"], "cliente": p["cli_razon"], "envio_real": envio_correo.activo(), **correo_corto(p, emp)})


def _logo_correo(emp: dict | None) -> str:
    """En el correo real el logo va por URL pública (Gmail y otros bloquean imágenes data:). Sin URL del portal, sin logo."""
    from urllib.parse import urlparse
    u = urlparse((valor("SELECT value FROM tblconfiguration WHERE setting='url_portal'") or "").strip())
    if (emp or {}).get("logo") or not (u.scheme in ("http", "https") and u.netloc):
        return ""
    return f"{u.scheme}://{u.netloc}/static/images/logofactura.png"


def cuerpo_correo(p: dict, emp: dict | None, mensaje: str, envio: bool = False) -> str:
    from .main import plantillas
    logo = _logo_correo(emp) if envio else _logo_data(emp)
    return plantillas.get_template("proforma_correo.html").render(p=p, emp=emp or {}, logo=logo, sim=_sim(p),
                                                                 parrafos=[x for x in mensaje.replace("\r", "").split("\n\n")], MONEDAS=corp.MONEDAS)


def _destinos(txt: str) -> list[str]:
    import re
    return [x for x in re.split(r"[,;\s]+", txt or "") if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", x)]


@r.get(BASE + "/{pid:int}/correo", response_class=HTMLResponse)
def correo(request: Request, pid: int):
    tablas()
    p, items, emp, cuentas = _cargar(pid)
    if not _puede_ver(request, p):
        return corp._ir(BASE, error="Proforma no encontrada")
    from . import envio_correo
    d = correo_defecto(p, emp)
    return _pagina(request, "proforma_correo_form.html", titulo=f"Enviar proforma {p['numero']}", p=p, emp=emp, c=d,
                   vista=cuerpo_correo(p, emp, d["mensaje"]), envio_real=envio_correo.activo())


@r.post(BASE + "/{pid:int}/correo/vista", response_class=HTMLResponse)
async def correo_vista(request: Request, pid: int):
    tablas()
    p, items, emp, cuentas = _cargar(pid)
    if not _puede_ver(request, p):
        return HTMLResponse("", status_code=404)
    f = await request.form()
    return HTMLResponse(cuerpo_correo(p, emp, str(f.get("mensaje") or "")[:6000]))


@r.post(BASE + "/{pid:int}/correo")
async def correo_enviar(request: Request, pid: int):
    tablas()
    p, items, emp, cuentas = _cargar(pid)
    if not _puede_ver(request, p):
        return corp._ir(BASE, error="Proforma no encontrada")
    f = await request.form()
    volver = f"{BASE}/{pid}/correo" if f.get("volver") not in ("lista", "ver") else (BASE if f.get("volver") == "lista" else f"{BASE}/{pid}")
    dest = _destinos(str(f.get("para") or ""))
    cc = [x for x in _destinos(str(f.get("cc") or "")) if x not in dest]
    if not dest:
        return corp._ir(volver, error="Escribe al menos un correo válido en Para")
    para, copia = ", ".join(dest), ", ".join(cc)
    if len(para) > 150 or len(copia) > 400:
        return corp._ir(volver, error="Demasiados destinatarios (Para hasta 150 caracteres, CC hasta 400)")
    asunto = corp._txt(f.get("asunto"), 50) or f"Proforma {p['numero']}"[:50]
    cuerpo = cuerpo_correo(p, emp, str(f.get("mensaje") or "")[:6000], envio=True)
    rem = ((emp or {}).get("correos") or "").split(",")[0].strip()[:150]
    from . import envio_correo
    op = int(_op(request).get("id") or 0)
    with engine.begin() as c:
        c.execute(text("INSERT INTO mail (userid, asunto, cuerpo, adjunto, enviado, estado, mailremitente, maildestino, cc, log, pdfpayu, facturaid) "
                       "VALUES (:u, :a, :b, :adj, NOW(), 'pendiente', :r, :d, :cc, 'En cola', '', 0)"),
                  {"u": int(p["cliente_id"] or 0), "a": asunto, "b": cuerpo, "adj": f"proforma:{pid}", "r": rem, "d": para, "cc": copia})
        c.execute(text("UPDATE iw_corp_proformas SET estado=IF(estado='borrador','enviada',estado), enviada=COALESCE(enviada, NOW()), "
                       "actualizado=NOW() WHERE id=:i"), {"i": pid})
    if p["cliente_id"]:
        corp._log(int(p["cliente_id"]), op, f"Proforma {p['numero']} enviada por correo a {para}" + (f" (CC {copia})" if copia else ""))
    msg = "Correo en cola: sale en menos de un minuto" if envio_correo.activo() else \
        "Correo guardado como PENDIENTE: el envío real de correos está apagado en Ajustes › Servidor de correo"
    return corp._ir(BASE if f.get("volver") == "lista" else f"{BASE}/{pid}", ok=f"{p['numero']}: {msg}")


@r.post(BASE + "/{pid:int}/estado")
async def estado(request: Request, pid: int):
    tablas()
    f = await request.form()
    p = fila("SELECT * FROM iw_corp_proformas WHERE id=:i", i=pid)
    if not _puede_ver(request, p):
        return corp._ir(BASE, error="Proforma no encontrada")
    nuevo = f.get("estado")
    if nuevo not in ESTADOS:
        return corp._ir(f"{BASE}/{pid}", error="Estado no válido")
    extra = ", enviada=COALESCE(enviada, NOW())" if nuevo == "enviada" else ", respondida=NOW()" if nuevo in ("aceptada", "rechazada") else ""
    with engine.begin() as c:
        c.execute(text(f"UPDATE iw_corp_proformas SET estado=:e{extra}, actualizado=NOW() WHERE id=:i"), {"e": nuevo, "i": pid})
    if p["cliente_id"]:
        corp._log(int(p["cliente_id"]), int(_op(request).get("id") or 0), f"Proforma {p['numero']}: {ESTADOS[nuevo]}")
    return corp._ir(f"{BASE}/{pid}", ok=f"Proforma marcada como {ESTADOS[nuevo].lower()}")


@r.post(BASE + "/{pid:int}/duplicar")
def duplicar(request: Request, pid: int):
    tablas()
    p = fila("SELECT * FROM iw_corp_proformas WHERE id=:i", i=pid)
    if not _puede_ver(request, p):
        return corp._ir(BASE, error="Proforma no encontrada")
    d = {k: v for k, v in dict(p).items() if k not in ("id", "numero", "anio", "correlativo", "creado", "actualizado", "enviada", "respondida", "creado_por")}
    d.update(estado="borrador", fecha=date.today())
    d.update(_cambio_cliente(p) or {})  # la copia es una proforma nueva: sale con el RUC y la razón social actuales
    with engine.begin() as c:
        d.update(_numerar(c, int(d["empresa_id"]), d["fecha"].year))
        nid = c.execute(text(f"INSERT INTO iw_corp_proformas ({', '.join(d)}, creado_por) VALUES ({', '.join(':' + k for k in d)}, :op)"),
                        {**d, "op": int(_op(request).get("id") or 0)}).lastrowid
        c.execute(text("INSERT INTO iw_corp_proforma_items (proforma_id, orden, clase, descripcion, detalle, cantidad, precio) "
                       "SELECT :n, orden, clase, descripcion, detalle, cantidad, precio FROM iw_corp_proforma_items WHERE proforma_id=:p"),
                  {"n": nid, "p": pid})
    return corp._ir(f"{BASE}/{nid}/editar", ok=f"Copia creada como {d['numero']}")


@r.post(BASE + "/{pid:int}/eliminar")
def eliminar(request: Request, pid: int):
    tablas()
    p = fila("SELECT * FROM iw_corp_proformas WHERE id=:i", i=pid)
    if not _puede_ver(request, p):
        return corp._ir(BASE, error="Proforma no encontrada")
    if p["estado"] != "borrador":
        return corp._ir(f"{BASE}/{pid}", error="Solo se eliminan borradores; las demás se anulan")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_corp_proforma_items WHERE proforma_id=:p"), {"p": pid})
        c.execute(text("DELETE FROM iw_corp_proformas WHERE id=:p"), {"p": pid})
    return corp._ir(BASE, ok=f"Borrador {p['numero']} eliminado")


def de_cliente(cid: int) -> list[dict]:
    """Proformas de un cliente corporativo (pestaña de la ficha)."""
    tablas()
    out = [dict(x) for x in filas("SELECT p.id, p.numero, p.fecha, p.validez, p.estado, p.moneda, p.total, p.creado_por, l.nombre responsable "
                                  "FROM iw_corp_proformas p LEFT JOIN login l ON l.id=p.creado_por WHERE p.cliente_id=:c ORDER BY p.id DESC", c=cid)]
    for x in out:
        x["sit"], x["sit_txt"] = situacion(x)
    return out
