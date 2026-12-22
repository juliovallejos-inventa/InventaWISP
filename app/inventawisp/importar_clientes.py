"""Ajustes › Importar clientes (Julio 21/12/2026), con el mismo recorrido que MikroWISP:

1. «Generar formato»: router, seguridad, control de velocidad, facturación y notificaciones → descarga un Excel con las
   mismas 40 columnas (y en el mismo orden) que la plantilla de MikroWISP, ya llenado con lo que hay en el router.
   Del MikroTik solo se LEE.
2. «Importar clientes»: se sube el Excel, se revisa fila por fila sin guardar nada y recién al confirmar se crean los
   clientes. Las filas con error no se importan y se descargan en un Excel con el motivo, para corregirlas y subirlas.

Crear los usuarios en el MikroTik es opcional y va apagado (al importar desde el router ya existen); si se marca, usa la
misma alta que un cliente nuevo, que no toca un usuario que ya existe.
"""
import io
import ipaddress
import json
import re
import threading
from datetime import date, datetime
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import text

from . import crud, phpser
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/ajustes/importar"
MAX_FILAS, MAX_MB = 5000, 8
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_REC = "0=Desactivado \nAntes del vencimiento\ndel -1 al -10\nDespués de vencimiento \ndel 1 al 25"
_AV = "0=Desactivado \n1=Correo \n2=SMS \n3=Correo + SMS"
# (clave, título): mismo orden que la plantilla de MikroWISP, así también sirven los Excel hechos para él
COLUMNAS = [
    ("id", "ID CLIENTE\nEjm: 10"), ("nombre", "Nombres completos"), ("estado", "Estado \n(ACTIVO o SUSPENDIDO)"), ("correo", "Email"),
    ("telefono", "Teléfono Fijo"), ("movil", "Teléfono móvil"), ("cedula", "Nº DNI/RUC"), ("pasarela", "Nº Pasarela"),
    ("codigo", "Contraseña portal cliente"), ("direccion_principal", "Dirección Principal"), ("nodo", "ID Router"),
    ("idperfil", "ID Plan Internet"), ("descripcion", "Descripción Factura"), ("costo", "Costo (Ejm: 100)"), ("ip", "IP v4"),
    ("ipap", "IP equipo receptor"), ("mac", "Nº MAC"), ("instalado", "Fecha Instalación \n(YYYY-MM-DD)"), ("pppuser", "Usuario PPP/Hotspot"),
    ("ppppass", "Contraseña PPP/Hotspot"), ("antena", "Tipo Antena\n0=Otro\n1=Ubiquiti M\n2=Ubiquiti AC\n3=Mikrotik\n4=Cambium ePMP"),
    ("user_ubnt", "Usuario Antena"), ("pass_ubnt", "Contraseña Antena"), ("emisor", "ID Emisor Conectado"),
    ("tipoipv4", "Tipo IPV4 \n0=Estático 1=Dinámico"), ("redipv4", "ID Red IPv4"), ("direccion", "Dirección del servicio"),
    ("coordenadas", "Coordenadas (Latitud,Longitud)"), ("tipopago", "Tipo pago \n0=Prepago 1=Postpago"), ("diapago", "Día de Pago \ndel 1 al 28"),
    ("impuesto", "Impuesto \nNO=Impuesto incluido \nSI=Más impuestos \nNADA=Ningún impuesto"), ("diafactura", "Crear Facturas (Días antes)\nDel 1 al 15"),
    ("meses", "Aplicar corte (Meses Vencidos)\n0=Desactivado \ndel 1 al 12"), ("corteautomatico", "Días de gracia (corte)\ndel 0 al 25"),
    ("tipoaviso", "Aviso nueva factura\n" + _AV), ("avisopantalla", "Aviso Pantalla \ndías antes del vencimiento \n0=Desactivado \nde 1 al 25"),
    ("tiporecordatorio", "Recordatorio de pago\n" + _AV), ("avisosms", "Recordatorio #1 \n" + _REC), ("avisosms2", "Recordatorio #2 \n" + _REC),
    ("avisosms3", "Recordatorio #3 \n" + _REC)]
CLAVES = [k for k, _ in COLUMNAS]
FACT = ("tipopago", "diapago", "diafactura", "impuesto", "corteautomatico", "meses")
NOTI = ("tipoaviso", "avisopantalla", "tiporecordatorio", "avisosms", "avisosms2", "avisosms3")
# valores de un cliente nuevo, para las celdas de facturación que vengan vacías
DEFECTO = {"tipopago": "0", "diapago": "1", "diafactura": "5", "impuesto": "NO", "corteautomatico": "5", "meses": "1", "tipoaviso": "0",
           "avisopantalla": "0", "tiporecordatorio": "0", "avisosms": "0", "avisosms2": "0", "avisosms3": "0"}
RANGOS = {"tipopago": (0, 1), "diapago": (1, 28), "diafactura": (0, 25), "corteautomatico": (0, 25), "meses": (0, 12), "tipoaviso": (0, 6),
          "avisopantalla": (0, 25), "tiporecordatorio": (0, 6), "avisosms": (-10, 25), "avisosms2": (-10, 25), "avisosms3": (-10, 25)}
SEGURIDAD = [("pppoe", "PPPoE (usuarios PPP)"), ("dhcp", "DHCP Leases"), ("arp", "Amarre IP/MAC (ARP)"), ("ninguna", "Ninguna")]
VELOCIDAD = [("perfil", "Perfil PPP"), ("colas", "Colas Simples"), ("ninguno", "Ninguno")]
LARGOS = {"nombre": 400, "cedula": 100, "telefono": 50, "pasarela": 160, "codigo": 15, "ipap": 30, "mac": 80, "pppuser": 60, "ppppass": 60,
          "direccion": 150, "coordenadas": 150}


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_import_clientes (id INT AUTO_INCREMENT PRIMARY KEY, fecha DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "operador INT NOT NULL, archivo VARCHAR(200) NOT NULL DEFAULT '', estado VARCHAR(12) NOT NULL DEFAULT 'revision', "
                       "opciones TEXT, total INT NOT NULL DEFAULT 0, creados INT NOT NULL DEFAULT 0, errores INT NOT NULL DEFAULT 0) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_import_clientes_filas (id INT AUTO_INCREMENT PRIMARY KEY, lote INT NOT NULL, nfila INT NOT NULL, "
                       "nombre VARCHAR(400) NOT NULL DEFAULT '', datos MEDIUMTEXT, estado VARCHAR(12) NOT NULL DEFAULT '', nota VARCHAR(1000) NOT NULL DEFAULT '', "
                       "cliente INT NOT NULL DEFAULT 0, KEY (lote)) DEFAULT CHARSET=utf8mb4"))
        # si el sistema se reinició a mitad de una importación, no puede quedar «importando» para siempre
        c.execute(text("UPDATE iw_import_clientes SET estado='cortado' WHERE estado='importando'"))


def _limpiar():
    """Los datos subidos llevan contraseñas PPP: lo que no se usó se borra a los 7 días."""
    with engine.begin() as c:
        c.execute(text("UPDATE iw_import_clientes_filas f JOIN iw_import_clientes l ON l.id=f.lote SET f.datos=NULL "
                       "WHERE f.datos IS NOT NULL AND l.estado<>'importando' AND l.fecha<DATE_SUB(NOW(), INTERVAL 7 DAY)"))


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    q = ("?ok=" + quote(ok)) if ok else (("?error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


def _op(request) -> int:
    return int(request.state.op["id"])


# ---------------------------------------------------------------- 1. generar formato
def _vel_k(v) -> int:
    """«500M», «500000K», «500000000» → Kbps."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kKmMgG]?)\s*", str(v or ""))
    if not m:
        return 0
    return int(float(m[1]) * {"k": 1, "m": 1000, "g": 1000000}[m[2].lower()]) if m[2] else int(float(m[1]) / 1000)


def _planes():
    from . import promociones
    promociones.tablas()
    promo = {int(x["idperfil"] or 0) for x in filas("SELECT idperfil FROM iw_promociones WHERE es_plan=1")}
    ps = [dict(x) for x in filas("SELECT id, plan, costo, profile, velocidad, is_disabled FROM perfiles")]
    # si dos planes comparten perfil o velocidad, primero el normal habilitado y no el promocional
    ps.sort(key=lambda p: (int(p["is_disabled"] or 0), int(p["id"]) in promo, int(p["id"])))
    return ps


def _plan_por(planes, perfil="", kbps=0):
    if perfil:
        for p in planes:
            if (p["profile"] or "") == perfil or f"Mkws_profile_{int(p['id'])}" == perfil:
                return p
    if kbps:
        for p in planes:
            if _vel_k(str(p["velocidad"] or "").split("/")[-1]) == kbps:
                return p
    return None


def _ip_sola(v) -> str:
    v = str(v or "").split(",")[0].split("/")[0].strip()
    try:
        return str(ipaddress.IPv4Address(v))
    except ValueError:
        return ""


def _red_de(ip: str, nodo: int, redes) -> int:
    for x in redes:
        if int(x["nodo"] or 0) == nodo:
            try:
                if ipaddress.ip_address(ip) in ipaddress.ip_network(f"{x['red']}/{x['cidr']}", strict=False):
                    return int(x["id"])
            except ValueError:
                continue
    return 0


def _nombre_de(comentario, defecto) -> str:
    n = re.sub(r"^\s*(InventaWISP|Inventa ISP)\s*:\s*", "", str(comentario or "")).strip()
    return n or str(defecto or "")


def leer_router(nodo: int, seguridad: str, velocidad: str, solo_nuevos: bool = True) -> list[dict]:
    """Clientes que hay en el MikroTik (solo lectura), listos para las columnas de la plantilla."""
    from . import mikrotik as mk
    if seguridad == "ninguna" and velocidad != "colas":
        return []
    api = mk.conectar(nodo)
    try:
        colas = {}
        if velocidad == "colas":
            for q in api.leer("/queue/simple/print"):
                ip = _ip_sola(q.get("target"))
                if ip and q.get("dynamic") != "true":
                    colas[ip] = q
        base = []
        if seguridad == "pppoe":
            for s in api.leer("/ppp/secret/print"):
                base.append({"nombre": _nombre_de(s.get("comment"), s.get("name")), "pppuser": s.get("name", ""), "ppppass": s.get("password", ""),
                             "ip": _ip_sola(s.get("remote-address")), "mac": s.get("caller-id", ""), "_perfil": s.get("profile", ""),
                             "_off": s.get("disabled") == "true"})
        elif seguridad == "dhcp":
            for s in api.leer("/ip/dhcp-server/lease/print"):
                if s.get("dynamic") != "true":
                    base.append({"nombre": _nombre_de(s.get("comment"), s.get("host-name") or s.get("address")), "ip": _ip_sola(s.get("address")),
                                 "mac": s.get("mac-address", ""), "_off": s.get("disabled") == "true"})
        elif seguridad == "arp":
            for s in api.leer("/ip/arp/print"):
                if s.get("dynamic") != "true":
                    base.append({"nombre": _nombre_de(s.get("comment"), s.get("address")), "ip": _ip_sola(s.get("address")),
                                 "mac": s.get("mac-address", ""), "_off": s.get("disabled") == "true"})
        else:
            for ip, q in colas.items():
                base.append({"nombre": _nombre_de(q.get("comment"), q.get("name")), "ip": ip, "_off": q.get("disabled") == "true"})
        cortados = {_ip_sola(x.get("address")) for x in api.leer("/ip/firewall/address-list/print", "?list=morosos")}
    finally:
        api.cerrar()
    from .clientes import _usadas
    ips = _usadas() if solo_nuevos else set()
    usuarios = {str(x["pppuser"]).strip().lower() for x in filas("SELECT pppuser FROM tblservicios WHERE pppuser<>''")} if solo_nuevos else set()
    planes, redes, out = _planes(), filas("SELECT id, red, cidr, nodo FROM ipv4"), []
    for x in base:
        if solo_nuevos and ((x["ip"] and x["ip"] in ips) or (x.get("pppuser") and x["pppuser"].strip().lower() in usuarios)):
            continue
        q = colas.get(x["ip"]) or {}
        kb = _vel_k(str(q.get("max-limit") or "").split("/")[-1])
        p = _plan_por(planes, x.pop("_perfil", "") if velocidad == "perfil" else "", kb)
        x.pop("_perfil", None)
        x["estado"] = "SUSPENDIDO" if x.pop("_off") or (x["ip"] and x["ip"] in cortados) else "ACTIVO"
        x.update(nodo=nodo, tipoipv4=0 if x["ip"] else 1, redipv4=_red_de(x["ip"], nodo, redes) if x["ip"] else 0, antena=0)
        if p:
            x.update(idperfil=int(p["id"]), descripcion=p["plan"], costo=float(p["costo"] or 0))
        out.append(x)
    return out


def excel(lista: list[dict], motivo: bool = False) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Clientes"
    ws.append([t for _, t in COLUMNAS] + (["Motivo del error"] if motivo else []))
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="10203A")
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    ws.row_dimensions[1].height = 110
    ws.freeze_panes = "C2"
    num = {"nodo", "idperfil", "costo", "antena", "emisor", "tipoipv4", "redipv4", *FACT, *NOTI} - {"impuesto"}
    for i, x in enumerate(lista, 2):
        for j, k in enumerate(CLAVES + (["_motivo"] if motivo else []), 1):
            v = x.get(k, "")
            if v in ("", None):
                continue
            if k in num:
                try:
                    v = float(v) if k == "costo" else int(v)
                except (ValueError, TypeError):
                    v = str(v)
            else:
                v = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(v))
            c = ws.cell(i, j, v)
            if isinstance(v, str):  # texto tal cual: ni fórmulas ni DNI que pierden el cero
                c.data_type, c.number_format = "s", "@"
    for j, k in enumerate(CLAVES, 1):
        ws.column_dimensions[get_column_letter(j)].width = {"nombre": 36, "direccion_principal": 34, "direccion": 34, "descripcion": 28,
                                                             "pppuser": 22, "ppppass": 22, "correo": 24}.get(k, 17)
        if k not in num:  # las filas que se llenen a mano también conservan los ceros
            for i in range(2 + len(lista), 202 + len(lista)):
                ws.cell(i, j).number_format = "@"
    if motivo:
        ws.column_dimensions[get_column_letter(len(CLAVES) + 1)].width = 60
    ay = wb.create_sheet("IDs de ayuda")
    ay.append(["Estos son los números que van en las columnas ID Router, ID Plan Internet, ID Red IPv4 e ID Emisor"])
    for titulo, sql in (("ROUTERS", "SELECT id, nodo n, '' e FROM server ORDER BY id"),
                        ("PLANES DE INTERNET", "SELECT id, plan n, CONCAT('S/ ', costo) e FROM perfiles WHERE is_disabled=0 ORDER BY id"),
                        ("REDES IPv4", "SELECT id, nombre n, CONCAT(red, '/', cidr, ' - router ', nodo) e FROM ipv4 ORDER BY nodo, id"),
                        ("EMISORES", "SELECT id, nombre n, ip e FROM emisores ORDER BY id")):
        ay.append([])
        ay.append([titulo])
        ay.cell(ay.max_row, 1).font = Font(bold=True)
        for x in filas(sql):
            ay.append([int(x["id"]), str(x["n"] or ""), str(x["e"] or "")])
    ay.column_dimensions["A"].width, ay.column_dimensions["B"].width, ay.column_dimensions["C"].width = 22, 44, 34
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _descarga(datos: bytes, nombre: str) -> Response:
    return Response(datos, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{nombre}"', "Cache-Control": "no-store"})


@r.get(BASE)
def inicio(request: Request):
    from .ajustes import _opc_config
    tablas()
    _limpiar()
    opc = {c.nombre: c for c in _opc_config()}
    plantillas, cfgs = filas("SELECT id, nombre, data FROM predeterminado ORDER BY id"), {}
    for x in plantillas:
        c = (phpser.loads(x["data"] or "") or {}).get("config") or {}
        cfgs[str(x["id"])] = {k: str(c.get(k, "")) for k in FACT + NOTI if str(c.get(k, "")) != ""}
    lotes = filas("SELECT l.*, o.nombre quien FROM iw_import_clientes l LEFT JOIN login o ON o.id=l.operador ORDER BY l.id DESC LIMIT 15")
    return _pagina(request, "importar_clientes.html", base=BASE, routers=filas("SELECT id, nodo FROM server ORDER BY id"), seguridad=SEGURIDAD,
                   velocidad=VELOCIDAD, fact=[opc[k] for k in FACT], noti=[opc[k] for k in NOTI], defecto=DEFECTO,
                   plantillas=[{"id": x["id"], "nombre": x["nombre"]} for x in plantillas], cfgs=cfgs, lotes=lotes)


@r.post(BASE + "/formato")
async def formato(request: Request):
    from fastapi.concurrency import run_in_threadpool
    f = await request.form()
    try:
        nodo = int(f.get("nodo") or 0)
        rt = fila("SELECT id, nodo FROM server WHERE id=:i", i=nodo)
        if not rt:
            raise ValueError("Selecciona el Router")
        seg = f.get("seguridad") if f.get("seguridad") in dict(SEGURIDAD) else "ninguna"
        vel = f.get("velocidad") if f.get("velocidad") in dict(VELOCIDAD) else "ninguno"
        lista = await run_in_threadpool(leer_router, nodo, seg, vel, bool(f.get("solo_nuevos")))
        cobro = {k: (f.get(k) if f.get(k) not in (None, "") else DEFECTO[k]) for k in FACT + NOTI}
        datos = await run_in_threadpool(excel, [{**x, **cobro} for x in lista])
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"No se pudo generar la plantilla: {e}"}, status_code=400)
    crud.log(0, _op(request), f"Importar clientes: plantilla generada del router {rt['nodo']} ({len(lista)} registros)")
    resp = _descarga(datos, f"clientes_{re.sub(r'[^A-Za-z0-9_-]', '_', rt['nodo'] or '')}_{date.today():%Y%m%d}.xlsx")
    resp.headers["X-Registros"] = str(len(lista))
    return resp


# ---------------------------------------------------------------- 2. revisar el Excel
def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    return str(v).strip()


def leer_excel(datos: bytes) -> list[dict]:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(datos), read_only=True, data_only=True)
    try:
        ws, out = wb.worksheets[0], []
        for i, f in enumerate(ws.iter_rows(max_col=len(CLAVES), values_only=True), 1):
            if i == 1:
                cab = [_txt(x).lower() for x in f] + [""] * 12
                if not cab[0].startswith("id cliente") or "nombre" not in cab[1] or "router" not in cab[10] or "plan" not in cab[11]:
                    raise ValueError("El archivo no tiene las columnas de la plantilla. Genera la plantilla y llena ese mismo Excel, sin mover las columnas")
                continue
            x = {k: _txt(f[j]) if j < len(f) else "" for j, k in enumerate(CLAVES)}
            if not any(x[k] for k in ("id", "nombre", "cedula", "ip", "pppuser")):
                continue  # fila vacía (o solo con la facturación por defecto)
            if len(f) > 6 and isinstance(f[6], (int, float)) and len(x["cedula"]) == 7:
                x["cedula"] = x["cedula"].zfill(8)  # Excel le quitó el cero al DNI
            x["_fila"] = i
            out.append(x)
            if len(out) > MAX_FILAS:
                raise ValueError(f"El archivo pasa de {MAX_FILAS} clientes: divídelo en partes")
        return out
    finally:
        wb.close()


def _fecha(v: str) -> str:
    if not v:
        return date.today().isoformat()
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S"):
        try:
            d = datetime.strptime(v, f)
            if 1990 <= d.year <= 2100:
                return d.strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"fecha de instalación no válida ({v}); usa AAAA-MM-DD")


def revisar(lista: list[dict], repetidos: bool = False) -> list[dict]:
    """Valida cada fila contra el sistema y contra el mismo archivo. Devuelve [{fila, nombre, estado: ok|aviso|error, nota, datos}]."""
    from . import ficha_unica
    from .clientes import _usadas
    norm = lambda s: " ".join(str(s or "").lower().split())  # noqa: E731
    ids = {int(x["id"]) for x in filas("SELECT id FROM usuarios")}
    docs, nombres = {}, {}
    for x in filas("SELECT id, nombre, cedula FROM usuarios"):
        if (x["cedula"] or "").strip():
            docs.setdefault(ficha_unica.limpio(x["cedula"]), int(x["id"]))
        nombres.setdefault(norm(x["nombre"]), int(x["id"]))
    ppp = {str(x["pppuser"]).strip().lower() for x in filas("SELECT pppuser FROM tblservicios WHERE pppuser<>''")}
    ips = _usadas()
    routers = {int(x["id"]) for x in filas("SELECT id FROM server")}
    planes = {int(x["id"]): x for x in filas("SELECT id, plan, costo FROM perfiles")}
    redes = filas("SELECT id, red, cidr, nodo FROM ipv4")
    red_nodo = {int(x["id"]): int(x["nodo"] or 0) for x in redes}
    emisores = {int(x["id"]) for x in filas("SELECT id FROM emisores")}
    v_id, v_ppp, v_ip, v_doc, out = {}, {}, {}, {}, []
    for x in lista:
        x, err, avi, n = dict(x), [], [], x["_fila"]

        def entero(k, nombre, defecto=0):
            v = x.get(k, "")
            if v == "":
                return defecto
            if not re.fullmatch(r"-?\d+", v):
                err.append(f"{nombre} debe ser un número ({v[:20]})")
                return defecto
            return int(v)

        if not x["nombre"]:
            err.append("falta el nombre")
        for k, mx in LARGOS.items():
            if len(x[k]) > mx:
                err.append(f"{k} es muy largo (máximo {mx} caracteres)")
        idc = entero("id", "ID CLIENTE")
        if idc and not 0 < idc <= 999999:
            err.append("ID CLIENTE fuera de rango (1 a 999999)")
        elif idc in ids:
            err.append(f"el ID CLIENTE {idc} ya existe en el sistema")
        elif idc and idc in v_id:
            err.append(f"ID CLIENTE repetido en la fila {v_id[idc]}")
        x["estado"] = x["estado"].upper() or "ACTIVO"
        if x["estado"] not in ("ACTIVO", "SUSPENDIDO"):
            err.append("el Estado debe ser ACTIVO o SUSPENDIDO")
        nodo = entero("nodo", "ID Router")
        if nodo not in routers:
            err.append(f"el ID Router {nodo} no existe" if nodo else "falta el ID Router")
        plan = entero("idperfil", "ID Plan Internet")
        if plan not in planes:
            err.append(f"el ID Plan Internet {plan} no existe" if plan else "falta el ID Plan Internet")
        else:
            x["descripcion"] = x["descripcion"] or planes[plan]["plan"]
        costo = x["costo"].replace("S/", "").strip()
        costo = costo.replace(",", ".") if "." not in costo else costo.replace(",", "")
        try:
            x["costo"] = f"{float(costo):.2f}" if costo else f"{float(planes[plan]['costo'] or 0):.2f}" if plan in planes else "0"
            if not 0 <= float(x["costo"]) < 1e9:
                raise ValueError
        except ValueError:
            err.append(f"el Costo no es un número ({x['costo'][:20]})")
        tipo = entero("tipoipv4", "Tipo IPV4", 0 if x["ip"] else 1)
        if tipo not in (0, 1, 2):
            err.append("Tipo IPV4 debe ser 0 o 1")
        if x["ip"]:
            ip = _ip_sola(x["ip"]) if "," not in x["ip"] else ""
            if not ip:
                err.append(f"la IP v4 no es válida ({x['ip'][:30]})")
            elif ip in ips:
                err.append(f"la IP {ip} ya la usa otro cliente")
            elif ip in v_ip:
                err.append(f"la IP {ip} se repite en la fila {v_ip[ip]}")
            x["ip"] = ip
        elif tipo == 0:
            err.append("falta la IP v4 (o pon Tipo IPV4 en 1 si es dinámica)")
        red = entero("redipv4", "ID Red IPv4")
        if red and red_nodo.get(red) != nodo:
            err.append(f"la ID Red IPv4 {red} no existe en ese router")
        elif not red and x["ip"]:
            red = _red_de(x["ip"], nodo, redes)
            if not red and nodo in routers:
                avi.append("la IP no está en ninguna red IPv4 registrada de ese router")
        u = x["pppuser"].lower()
        if u and u in ppp:
            err.append(f"el usuario PPP {x['pppuser']} ya existe en el sistema")
        elif u and u in v_ppp:
            err.append(f"el usuario PPP se repite en la fila {v_ppp[u]}")
        elif u and not x["ppppass"]:
            avi.append("el usuario PPP va sin contraseña")
        antena, emisor = entero("antena", "Tipo Antena"), entero("emisor", "ID Emisor")
        if antena not in range(5):
            err.append("Tipo Antena debe ser de 0 a 4")
        if emisor and emisor not in emisores:
            err.append(f"el ID Emisor {emisor} no existe")
        try:
            x["instalado"] = _fecha(x["instalado"])
        except ValueError as e:
            err.append(str(e))
        if x["coordenadas"]:
            m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*[,; ]\s*(-?\d+(?:\.\d+)?)\s*", x["coordenadas"])
            if not m or abs(float(m[1])) > 180 or abs(float(m[2])) > 180:
                avi.append("coordenadas no válidas: se dejan vacías")
                x["coordenadas"] = ""
            else:
                a, b = m[1], m[2]
                if float(a) < -60 and float(b) > -25:  # vinieron como longitud,latitud (así lo rotula MikroWISP)
                    a, b = b, a
                x["coordenadas"] = f"{a},{b}"
        for k, (mn, mx) in RANGOS.items():
            nom = dict(COLUMNAS)[k].split("\n")[0].strip()
            v = entero(k, nom, int(DEFECTO[k]))
            if not mn <= v <= mx:
                err.append(f"{nom} debe estar entre {mn} y {mx}")
            x[k] = v
        x["impuesto"] = x["impuesto"].upper() or "NO"
        if x["impuesto"] not in ("NO", "SI", "NADA"):
            err.append("Impuesto debe ser NO, SI o NADA")
        doc = x["cedula"]
        doc = ficha_unica.limpio(doc)
        ya = docs.get(doc) if doc else nombres.get(norm(x["nombre"]))
        if ya:
            t = f"ya hay un cliente con ese {'documento' if doc else 'nombre'} (Nº {ya})"
            (err if doc and ficha_unica.es_doc(doc) else avi if repetidos else err).append(t)  # una sola ficha por documento (Julio 22/12)
        elif doc and doc in v_doc:
            (err if ficha_unica.es_doc(doc) else avi if repetidos else err).append(f"el documento se repite en la fila {v_doc[doc]}")
        elif not doc:
            avi.append("sin DNI/RUC")
        x.update(id=idc, nodo=nodo, idperfil=plan, tipoipv4=tipo, redipv4=red, antena=antena, emisor=emisor)
        if not err:  # solo reservan las filas que sí se van a importar
            for d, k in ((v_id, idc), (v_ppp, u), (v_ip, x["ip"]), (v_doc, doc)):
                if k:
                    d.setdefault(k, n)
        out.append({"fila": n, "nombre": x["nombre"], "estado": "error" if err else "aviso" if avi else "ok",
                    "nota": "; ".join(err or avi)[:1000], "datos": x})
    return out


@r.post(BASE + "/revisar")
async def subir(request: Request):
    from fastapi.concurrency import run_in_threadpool
    tablas()
    f = await request.form()
    up = f.get("archivo")
    if up is None or not getattr(up, "filename", "").lower().endswith(".xlsx"):
        return _ir(BASE, error="Selecciona la plantilla en formato .xlsx")
    datos = await up.read()
    if len(datos) > MAX_MB * 1024 * 1024:
        return _ir(BASE, error=f"El archivo pasa de {MAX_MB} MB")
    opciones = {"repetidos": bool(f.get("repetidos"))}
    try:
        original = await run_in_threadpool(leer_excel, datos)
        if not original:
            raise ValueError("La plantilla no tiene clientes: llena al menos una fila")
        res = await run_in_threadpool(revisar, original, opciones["repetidos"])
    except ValueError as e:
        return _ir(BASE, error=str(e))
    except Exception:  # noqa: BLE001 - archivo dañado o que no es un Excel
        return _ir(BASE, error="No se pudo leer el archivo. ¿Es un Excel .xlsx?")
    with engine.begin() as c:
        lote = c.execute(text("INSERT INTO iw_import_clientes (operador, archivo, opciones, total, errores) VALUES (:o, :a, :p, :t, :e)"),
                         {"o": _op(request), "a": up.filename[:200], "p": json.dumps(opciones), "t": len(res),
                          "e": sum(1 for x in res if x["estado"] == "error")}).lastrowid
        # de las filas con error se guarda lo que vino en el Excel, para devolverlo tal cual con su motivo
        c.execute(text("INSERT INTO iw_import_clientes_filas (lote, nfila, nombre, datos, estado, nota) VALUES (:l, :n, :nom, :d, :e, :t)"),
                  [{"l": lote, "n": x["fila"], "nom": x["nombre"][:400], "d": json.dumps(o if x["estado"] == "error" else x["datos"], ensure_ascii=False),
                    "e": x["estado"], "t": x["nota"]} for x, o in zip(res, original)])
    return _ir(f"{BASE}/{lote}")


@r.get(BASE + "/{lote:int}")
def ver(request: Request, lote: int):
    from .clientes import _zonas
    tablas()
    lt = fila("SELECT l.*, o.nombre quien FROM iw_import_clientes l LEFT JOIN login o ON o.id=l.operador WHERE l.id=:i", i=lote)
    if not lt:
        return _ir(BASE, error="Importación no encontrada")
    fs, routers = [], {int(x["id"]): x["nodo"] for x in filas("SELECT id, nodo FROM server")}
    planes = {int(x["id"]): x["plan"] for x in filas("SELECT id, plan FROM perfiles")}
    for x in filas("SELECT nfila, nombre, datos, estado, nota, cliente FROM iw_import_clientes_filas WHERE lote=:l ORDER BY nfila", l=lote):
        d = json.loads(x["datos"] or "{}")
        n = lambda k: int(d[k]) if str(d.get(k, "")).isdigit() else 0  # noqa: E731
        fs.append({**{k: x[k] for k in ("nfila", "nombre", "estado", "nota", "cliente")}, "cedula": d.get("cedula", ""), "ip": d.get("ip", ""),
                   "pppuser": d.get("pppuser", ""), "costo": d.get("costo", ""), "router": routers.get(n("nodo"), ""), "plan": planes.get(n("idperfil"), "")})
    cta = {e: sum(1 for x in fs if x["estado"] == e) for e in ("ok", "aviso", "error", "creado", "fallo")}
    return _pagina(request, "importar_clientes_lote.html", base=BASE, l=lt, filas=fs, cta=cta, listos=cta["ok"] + cta["aviso"], zonas=_zonas(),
                   hay_datos=bool(valor("SELECT COUNT(*) FROM iw_import_clientes_filas WHERE lote=:l AND datos IS NOT NULL AND estado IN ('error','fallo')", l=lote)))


@r.get(BASE + "/{lote:int}/estado.json")
def progreso(lote: int):
    lt = fila("SELECT estado, total, creados, errores FROM iw_import_clientes WHERE id=:i", i=lote) or {}
    pend = valor("SELECT COUNT(*) FROM iw_import_clientes_filas WHERE lote=:l AND estado IN ('ok','aviso')", l=lote) or 0
    return JSONResponse({**lt, "pendientes": int(pend)})


@r.get(BASE + "/{lote:int}/errores.xlsx")
def errores(lote: int):
    xs = filas("SELECT datos, nota FROM iw_import_clientes_filas WHERE lote=:l AND estado IN ('error','fallo') AND datos IS NOT NULL ORDER BY nfila", l=lote)
    if not xs:
        return _ir(f"{BASE}/{lote}", error="No hay filas con error para descargar")
    return _descarga(excel([{**json.loads(x["datos"]), "_motivo": x["nota"]} for x in xs], motivo=True), f"clientes_por_corregir_{lote}.xlsx")


@r.post(BASE + "/{lote:int}/descartar")
def descartar(request: Request, lote: int):
    with engine.begin() as c:
        n = c.execute(text("UPDATE iw_import_clientes SET estado='descartado' WHERE id=:i AND estado IN ('revision','cortado')"), {"i": lote}).rowcount
        if n:
            c.execute(text("UPDATE iw_import_clientes_filas SET datos=NULL WHERE lote=:l"), {"l": lote})
    return _ir(BASE, ok="Importación descartada" if n else "")


# ---------------------------------------------------------------- 3. importar
def crear_cliente(x: dict, opciones: dict, op: int) -> tuple[int, int]:
    """Crea cliente, configuración de cobro y servicio en una sola transacción (o todo o nada)."""
    from .clientes import _azar
    usuario = {k: x[k] for k in ("nombre", "estado", "correo", "telefono", "movil", "cedula", "pasarela", "direccion_principal")}
    usuario.update(codigo=x["codigo"] or _azar(6), Vendedor="", Telefonos="", origen="")
    if x["id"]:
        usuario["id"] = x["id"]
    cobro = {k: x[k] for k in FACT + NOTI}
    cobro.update(zona=int(opciones.get("zona") or 0), tipo_estrato=1, mora="", reconexion="", fecha_factura="0000-00-00",
                 invoice_electronic=1 if opciones.get("comprobante") else 0, otros_impuestos=phpser.dumps({1: "0", 2: "0", 3: "0"}))
    if x["estado"] == "SUSPENDIDO":
        cobro["fecha_suspendido"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    serv = {k: x[k] for k in ("nodo", "idperfil", "descripcion", "costo", "tipoipv4", "redipv4", "ip", "ipap", "mac", "instalado", "pppuser", "ppppass",
                              "antena", "user_ubnt", "pass_ubnt", "emisor", "coordenadas", "direccion")}
    serv["direccion"] = (x["direccion"] or x["direccion_principal"])[:150]
    serv.update(tiposervicio="internet", status_user="OFFLINE", firewall_state="")
    datos = [(t, crud.completar(t, d)) for t, d in (("usuarios", usuario), ("tblavisouser", {**cobro, "cliente": 0}), ("tblservicios", {**serv, "idcliente": 0}))]
    with engine.begin() as c:
        # se vuelve a mirar al momento de crear: pudo registrarse otro cliente después de la revisión
        from . import ficha_unica
        ficha_unica.verificar(x["cedula"])
        if x["pppuser"] and c.execute(text("SELECT COUNT(*) FROM tblservicios WHERE pppuser=:u"), {"u": x["pppuser"]}).scalar():
            raise ValueError("el usuario PPP ya existe en el sistema")
        if x["ip"] and c.execute(text("SELECT COUNT(*) FROM tblservicios WHERE FIND_IN_SET(:i, REPLACE(ip, ' ', ''))"), {"i": x["ip"]}).scalar():
            raise ValueError(f"la IP {x['ip']} ya la usa otro cliente")

        def ins(t, d):
            return c.execute(text(f"INSERT INTO `{t}` ({', '.join('`' + k + '`' for k in d)}) VALUES ({', '.join(':' + k for k in d)})"), d).lastrowid
        cid = int(x["id"] or ins(*datos[0]))
        if x["id"]:
            ins(*datos[0])
        ins(datos[1][0], {**datos[1][1], "cliente": cid})
        sid = int(ins(datos[2][0], {**datos[2][1], "idcliente": cid}))
    return cid, sid


def _marcar(fid: int, estado: str, nota: str, cid: int = 0, borrar: bool = False):
    with engine.begin() as c:
        c.execute(text("UPDATE iw_import_clientes_filas SET estado=:e, nota=:n, cliente=:c" + (", datos=NULL" if borrar else "") + " WHERE id=:i"),
                  {"e": estado, "n": nota[:1000], "c": cid, "i": fid})


def ejecutar(lote: int, op: int):
    from . import promociones, provision
    opciones = json.loads(valor("SELECT opciones FROM iw_import_clientes WHERE id=:i", i=lote) or "{}")
    creados = 0
    try:
        for f in filas("SELECT id, datos FROM iw_import_clientes_filas WHERE lote=:l AND estado IN ('ok','aviso') AND datos IS NOT NULL ORDER BY nfila", l=lote):
            try:
                x = json.loads(f["datos"])
                cid, sid = crear_cliente(x, opciones, op)
            except Exception as e:  # noqa: BLE001 - una fila mala no detiene a las demás
                _marcar(f["id"], "fallo", str(getattr(e, "orig", e))[:300])
                continue
            creados += 1
            notas = []
            try:
                promociones.al_guardar_servicio(sid, cid, x["idperfil"], date.fromisoformat(x["instalado"]), op)
            except Exception as e:  # noqa: BLE001
                notas.append(f"promoción del plan no asignada: {e}")
            if opciones.get("mikrotik") and x["pppuser"]:
                notas.append(provision.seguro(provision.alta, sid) or "")
            nota = "; ".join(n for n in notas if n)
            _marcar(f["id"], "creado", nota, cid, borrar=True)
            crud.log(cid, op, f"Cliente importado desde Excel ({x['nombre']}) - importación Nº {lote}" + (f" | {nota}" if nota else ""))
            if creados % 10 == 0:
                with engine.begin() as c:
                    c.execute(text("UPDATE iw_import_clientes SET creados=:n WHERE id=:i"), {"n": creados, "i": lote})
    finally:
        with engine.begin() as c:
            c.execute(text("UPDATE iw_import_clientes l SET estado='terminado', "
                           "creados=(SELECT COUNT(*) FROM iw_import_clientes_filas f WHERE f.lote=l.id AND f.estado='creado'), "
                           "errores=(SELECT COUNT(*) FROM iw_import_clientes_filas f WHERE f.lote=l.id AND f.estado IN ('error','fallo')) WHERE l.id=:i"), {"i": lote})
        crud.log(0, op, f"Importación de clientes Nº {lote} terminada: {creados} creados")


@r.post(BASE + "/{lote:int}/iniciar")
async def iniciar(request: Request, lote: int):
    f = await request.form()
    if not valor("SELECT COUNT(*) FROM iw_import_clientes_filas WHERE lote=:l AND estado IN ('ok','aviso') AND datos IS NOT NULL", l=lote):
        return _ir(f"{BASE}/{lote}", error="No hay filas listas para importar")
    op = json.loads(valor("SELECT opciones FROM iw_import_clientes WHERE id=:i", i=lote) or "{}")
    op.update(zona=int(f.get("zona") or 0) if str(f.get("zona") or "0").isdigit() else 0, comprobante=f.get("comprobante") == "1", mikrotik=bool(f.get("mikrotik")))
    with engine.begin() as c:  # el cambio de estado evita que un doble clic importe dos veces
        n = c.execute(text("UPDATE iw_import_clientes SET estado='importando', opciones=:o WHERE id=:i AND estado IN ('revision','cortado')"),
                      {"o": json.dumps(op), "i": lote}).rowcount
    if not n:
        return _ir(f"{BASE}/{lote}", error="Esta importación ya se ejecutó")
    threading.Thread(target=ejecutar, args=(lote, _op(request)), daemon=True, name=f"importar-{lote}").start()
    return _ir(f"{BASE}/{lote}")
