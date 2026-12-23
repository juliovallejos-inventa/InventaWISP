"""Diseño moderno de recibos y correos (estilo pedido por Julio, con los datos y formas de pago de Inventa).

- /facturas/{id}/pdf y /recibo usan este diseño (Ajustes: diseno_documentos = moderno | mikrowisp).
- correo_html(fid, tipo) arma el correo de "recibo disponible" o "confirmación de pago".
Datos de pago tomados de https://inventa.pe/formas-de-pago/ (editables en iw_ajustes, claves pago_*).
"""
from datetime import date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .db import fila, filas

r = APIRouter()
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
PREDETERMINADO = {
    "pago_bcp_agente": "10536",
    "pago_banca_empresa": "Inventa Telecomunicaciones",
    "pago_yape_empresa": "Yape inventa",
    "contacto_whatsapp": "938 111 457",
    "contacto_telefonos": "0800-80383 · 074-643100",
    "contacto_correo": "informes@inventatelecom.com",  # Julio 23/12
    "contacto_web": "inventa.pe",
    "contacto_facebook": "inventatelecom",
    "contacto_direccion": "Ca. Fraternidad #1585 - Chiclayo, Perú",
    "url_formas_pago": "https://inventa.pe/formas-de-pago/",
    "url_logo_correo": "https://inventa.pe/wp-content/themes/inventaV2/images/logo-inventa3.png",  # URL pública (dada por Julio)
}


def ajustes() -> dict:
    a = dict(PREDETERMINADO)
    try:
        a.update({x["clave"]: x["valor"] for x in filas("SELECT clave, valor FROM iw_ajustes WHERE clave LIKE 'pago\\_%' OR clave LIKE 'contacto\\_%' "
                                                         "OR clave IN ('url_formas_pago','diseno_documentos','url_logo_correo')") if x["valor"]})
    except Exception:  # noqa: BLE001
        pass
    emp = {x["setting"]: x["value"] for x in filas("SELECT setting, value FROM tblconfiguration WHERE setting IN "
                                                   "('nombre_empresa','direccion_empresa','telefono_empresa','ruc_empresa')")}
    a.update(emp)
    # enlaces directos (Julio 23/12): tocar el WhatsApp abre el chat y tocar el teléfono llama
    w = "".join(ch for ch in str(a.get("contacto_whatsapp") or "") if ch.isdigit())
    a["wa_link"] = f"https://wa.me/{'51' + w if len(w) == 9 else w}" if w else ""
    t = "".join(ch for ch in str(a.get("contacto_telefonos") or "").split("·")[0] if ch.isdigit())
    a["tel_link"] = f"tel:{t}" if t else ""
    return a


def _d(v):
    return v if isinstance(v, date) else None


def contexto(fid: int) -> dict:
    f = fila("SELECT f.*, u.nombre, u.cedula, u.direccion_principal, u.correo, u.id uid FROM facturas f "
             "JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=fid)
    if not f:
        raise ValueError("Factura no encontrada")
    cid = int(f["uid"])
    cobro = fila("SELECT corteautomatico, diapago FROM tblavisouser WHERE cliente=:c", c=cid) or {}
    venc = _d(f["vencimiento"]) or date.today()
    emit = _d(f["emitido"]) or date.today()
    corte = venc + timedelta(days=int(cobro.get("corteautomatico") or 0))
    periodo = (venc.replace(day=1) - timedelta(days=1)) if int(f["tipo"] or 0) == 2 else emit
    ini = periodo.replace(day=1)
    fin = (ini + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    items = filas("SELECT descripcion, cantidad, unidades FROM facturaitems WHERE idfactura=:i ORDER BY id", i=fid)
    for it in items:
        it["importe"] = Decimal(it["cantidad"] or 0) * int(it["unidades"] or 1)
    plan = fila("SELECT p.plan FROM tblservicios s JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:c ORDER BY s.id LIMIT 1", c=cid)
    total = Decimal(f["total"] or 0)
    sub = (total / Decimal("1.18")).quantize(Decimal("0.01"))
    deuda = Decimal(fila("SELECT COALESCE(SUM(total),0) t FROM facturas WHERE idcliente=:c AND estado='No pagado' AND id<>:i AND id<:i",
                         c=cid, i=fid)["t"] or 0)
    hist = list(reversed(filas("SELECT vencimiento, total FROM facturas WHERE idcliente=:c AND estado<>'anulado' AND tipo=2 AND id<=:i "
                               "ORDER BY id DESC LIMIT 5", c=cid, i=fid)))
    maxh = max([float(h["total"] or 0) for h in hist] + [1])
    for h in hist:
        v = _d(h["vencimiento"]) or venc
        m = (v.replace(day=1) - timedelta(days=1))
        h["mes"], h["alto"] = MESES[m.month - 1][:3], round(float(h["total"] or 0) * 100 / maxh)
    cobrado = Decimal(f["cobrado"] or 0)
    return {"f": f, "a": ajustes(), "mes": MESES[periodo.month - 1], "anio": periodo.year, "emitido": emit, "venc": venc, "corte": corte,
            "ini": ini, "fin": fin, "items": items, "plan": (plan or {}).get("plan") or "", "total": total, "sub": sub, "igv": total - sub,
            "deuda": deuda, "pagos": cobrado, "a_pagar": (total - cobrado if f["estado"] == "No pagado" else Decimal(0)) + deuda,
            "hist": hist, "pagado": f["estado"] == "pagado", "mensaje_personalizado": _msj(cid), "nombre_corto": _saludo(f["nombre"], f["cedula"])}


def _saludo(nombre, doc) -> str:
    """«Hola Zoila» a una persona; a una empresa (RUC 20…) se le saluda con su razón social completa, no con la primera palabra."""
    n = " ".join((nombre or "").split())
    if not n:
        return ""
    d = "".join(ch for ch in str(doc or "") if ch.isdigit())
    return n if len(d) == 11 and d.startswith("20") else n.split()[0].title()


def _msj(cid: int) -> str:
    from .plantillas import _msj as m
    return m(cid)


def qr_svg(texto: str, escala: int = 3) -> str:
    """QR en SVG (data URI) para imprimir en el recibo."""
    import base64
    import io
    import segno
    b = io.BytesIO()
    segno.make(texto, error="m").save(b, kind="svg", scale=escala, border=1, dark="#0f1b2e")
    return "data:image/svg+xml;base64," + base64.b64encode(b.getvalue()).decode()


# ---------------------------------------------------------------- formatos editables (Ajustes > Editor plantillas)
# Cada formato (recibo, correo recibo disponible, correo confirmación de pago) tiene el diseño Original (archivo del sistema)
# y las versiones que crea el administrador (tabla iw_plantillas). La versión en uso se guarda en iw_ajustes
# 'tpl_activa:<clave>' = 0 (original) | id de iw_plantillas | 'mikrowisp' (solo recibo: formatos heredados).
ARCHIVOS = {"factura": "recibo_moderno.html", "recibo": "recibo_moderno.html", "correo-factura": "correo_recibo.html", "correo-pago": "correo_recibo.html"}
# correos modernos de avisos (Julio 23/12: «si no hay modernas, actualízalas»): tipo -> (clave del formato, tipoaviso MikroWISP)
CORREOS = {"factura": ("correo-factura", "newfactura"), "pago": ("correo-pago", "confirmacion"),
           "aviso1": ("correo-aviso1", "avisosms"), "aviso2": ("correo-aviso2", "avisosms2"), "aviso3": ("correo-aviso3", "avisosms3"),
           "corte": ("correo-corte", "avisocorte"), "bienvenida": ("correo-bienvenida", "newuser"),
           "reconexion": ("correo-reconexion", "reconexion"),
           "router_caido": ("correo-router-caido", "downnodo"), "router_conectado": ("correo-router-conectado", "upnodo")}
for _t, (_c, _m) in CORREOS.items():
    ARCHIVOS.setdefault(_c, "correo_aviso.html")
# tipo de correo según la plantilla MikroWISP que usaba cada aviso
CORREO_DE_MW = {m: t for t, (c, m) in CORREOS.items()}
_TABLA = False


def tabla():
    global _TABLA
    if not _TABLA:
        from sqlalchemy import text
        from .db import engine
        with engine.begin() as c:
            c.execute(text("CREATE TABLE IF NOT EXISTS iw_plantillas (id INT AUTO_INCREMENT PRIMARY KEY, clave VARCHAR(30) NOT NULL, "
                           "nombre VARCHAR(120) NOT NULL, html MEDIUMTEXT NOT NULL, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
                           "actualizado DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, KEY (clave))"))
            # motor: jinja (diseño moderno) | mw (copia de una plantilla MikroWISP, variables {nombre_cliente}...)
            c.execute(text("ALTER TABLE iw_plantillas ADD COLUMN IF NOT EXISTS motor VARCHAR(10) NOT NULL DEFAULT 'jinja', "
                           "ADD COLUMN IF NOT EXISTS asunto VARCHAR(200) NOT NULL DEFAULT ''"))
            # Julio 23/12: el correo de contacto es informes@inventatelecom.com (si quedó guardado el antiguo, se corrige)
            c.execute(text("UPDATE iw_ajustes SET valor='informes@inventatelecom.com' WHERE clave='contacto_correo' AND valor='informes@inventa.pe'"))
            # las copias hechas antes con la clave MikroWISP (p. ej. «avisosms») pasan a la clave del formato moderno
            for _t, (clave, mw) in CORREOS.items():
                if clave in ("correo-factura", "correo-pago"):
                    continue
                c.execute(text("UPDATE iw_plantillas SET clave=:n WHERE clave=:v"), {"n": clave, "v": mw})
                c.execute(text("INSERT IGNORE INTO iw_ajustes (clave, valor) SELECT :n, valor FROM iw_ajustes WHERE clave=:v"),
                          {"n": "tpl_activa:" + clave, "v": "tpl_activa:" + mw})
            # Julio 23/12: «las que cambies, déjalas seleccionadas por defecto»: una sola vez, todos los correos de avisos
            # quedan con el diseño moderno en uso (luego cada uno se puede cambiar con «Usar esta»)
            if not c.execute(text("SELECT 1 FROM iw_ajustes WHERE clave='tpl_modernas_v1'")).scalar():
                for _t, (clave, mw) in CORREOS.items():
                    c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES (:c, '0') ON DUPLICATE KEY UPDATE valor='0'"),
                              {"c": "tpl_activa:" + clave})
                c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES ('tpl_modernas_v1', NOW())"))
        _TABLA = True


def activa(clave: str) -> str:
    try:
        tabla()
    except Exception:  # noqa: BLE001
        pass
    try:
        x = fila("SELECT valor FROM iw_ajustes WHERE clave=:c", c="tpl_activa:" + clave)
    except Exception:  # noqa: BLE001
        x = None
    if x and x["valor"]:
        return x["valor"]
    if clave not in ARCHIVOS or (clave in ("recibo", "factura") and ajustes().get("diseno_documentos") == "mikrowisp"):
        return "mikrowisp"
    return "0"


def es_moderno(clave: str) -> bool:
    """True si la versión en uso es el diseño moderno (original o copia jinja)."""
    a = activa(clave)
    if a == "0":
        return clave in ARCHIVOS
    if a.isdigit():
        v = version(int(a))
        return bool(v) and v["motor"] == "jinja"
    return False


def version(vid: int) -> dict | None:
    tabla()
    return fila("SELECT * FROM iw_plantillas WHERE id=:i", i=vid) if vid else None


def versiones(clave: str) -> list:
    tabla()
    return filas("SELECT id, nombre, motor, actualizado FROM iw_plantillas WHERE clave=:c ORDER BY id", c=clave)


def fuente_original(nombre: str) -> str:
    from .main import plantillas
    return plantillas.env.loader.get_source(plantillas.env, nombre)[0]


_ENV = None


def _env():
    """Entorno Jinja aislado (sandbox) para las plantillas que edita el administrador."""
    global _ENV
    if _ENV is None:
        from jinja2.sandbox import SandboxedEnvironment
        from .main import plantillas
        _ENV = SandboxedEnvironment(autoescape=True)
        _ENV.filters.update(plantillas.env.filters)
        _ENV.globals.update(plantillas.env.globals)
    return _ENV


def render_formato(clave: str, ctx: dict, fuente: str | None = None, vid: int | None = None) -> str:
    """Renderiza con la fuente dada, la versión vid, o la versión en uso del formato."""
    if "boton_web" not in ctx and ctx.get("tipo"):  # botón web al final del correo (Configuración de mensajes › Botón web)
        from .notificar import AVISO_DE_CORREO, boton_web
        av = AVISO_DE_CORREO.get(ctx["tipo"])
        ctx = {**ctx, "boton_web": boton_web(av) if av else {}}
    if fuente is None:
        if vid is None:
            a = activa(clave)
            vid = int(a) if a.isdigit() else 0
        v = version(vid)
        fuente = v["html"] if v and v["motor"] == "jinja" else ""
    if fuente:
        return _env().from_string(fuente).render(**ctx)
    from .main import plantillas
    return plantillas.get_template(ARCHIVOS[clave]).render(**ctx)


def ctx_recibo(fid: int) -> dict:
    ctx = contexto(fid)
    ctx["qr_pago"] = qr_svg(ctx["a"]["url_formas_pago"])
    return ctx


def recibo(request: Request, fid: int, clave: str = "recibo") -> HTMLResponse:
    return HTMLResponse(render_formato(clave, {**ctx_recibo(fid), "request": request}))


def asunto_correo(tipo: str, ctx: dict) -> str:
    f, nodo = ctx.get("f") or {}, ctx.get("nodo") or {}
    venc = ctx.get("venc")
    return {"pago": f"Confirmamos tu pago – Recibo N° {int(f.get('id') or 0):08d}",
            "factura": f"Tu recibo de {str(ctx.get('mes') or '').capitalize()} {ctx.get('anio') or ''} está disponible",
            "aviso1": f"Recordatorio: tu recibo vence el {venc.strftime('%d/%m/%Y')}" if venc else "Recordatorio de pago",
            "aviso2": "Aviso de corte: realiza tu pago hoy",
            "aviso3": "Último aviso de pago – evita el corte de tu servicio",
            "corte": "Tu servicio de internet fue suspendido",
            "bienvenida": "¡Bienvenido(a)! Gracias por elegirnos",
            "reconexion": "Tu servicio de internet fue reactivado",
            "router_caido": f"Router caído: {nodo.get('nombre', '')}",
            "router_conectado": f"Router en línea: {nodo.get('nombre', '')}"}.get(tipo, "Aviso")


def correo_html(fid: int, tipo: str = "factura") -> tuple[str, str]:
    """(asunto, html) del correo de ese aviso con la plantilla EN USO: la moderna (original o copia) o la de MikroWISP.
    tipo: factura | pago | aviso1 | aviso2 | aviso3 | corte | bienvenida | reconexion."""
    clave, mw = CORREOS.get(tipo, CORREOS["factura"])
    if not es_moderno(clave):  # formato MikroWISP (o una copia suya) elegido en Ajustes > Editor plantillas
        from .plantillas import datos_factura, formato, render
        p = formato(mw)
        if p:
            d = datos_factura(fid)
            return render(p["asuntofactura"] or "", d), render(p["html"] or "", d)
        return "", ""
    ctx = contexto(fid)
    ctx["tipo"] = tipo
    return asunto_correo(tipo, ctx), render_formato(clave, ctx)


def correo_alerta_html(caido: bool, nodo: dict) -> tuple[str, str] | None:
    """Correo moderno de alerta de router para el personal, o None si en uso está la plantilla MikroWISP."""
    tipo = "router_caido" if caido else "router_conectado"
    clave = CORREOS[tipo][0]
    if not es_moderno(clave):
        return None
    ctx = {"a": ajustes(), "tipo": tipo, "nodo": nodo, "f": {}, "nombre_corto": ""}
    return asunto_correo(tipo, ctx), render_formato(clave, ctx)


@r.get("/facturas/{fid:int}/correo-vista", response_class=HTMLResponse)
def correo_vista(fid: int, tipo: str = "factura"):
    return HTMLResponse(correo_html(fid, tipo)[1])
