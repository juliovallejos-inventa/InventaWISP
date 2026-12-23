"""Plantillas (tabla `formatos`, las mismas que Inventa ya editó en MikroWISP): factura, recibo,
recibo POS, correos, SMS, avisos, contrato…

- Editor en Ajustes > Editor plantillas (HTML con vista previa en vivo y variables).
- Impresión de factura / recibo / ticket POS reemplazando las variables {…} con los datos reales.
"""
import html as _html
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import text

from .crud import ajustes_leer
from .db import engine, fila, filas

r = APIRouter()

NOMBRES = {
    "factura": "Formato Factura PDF", "recibo": "Formato Recibo PDF", "recibopos": "Recibo POS (ticket)",
    "recibopos80": "Recibo POS 80mm", "newfactura": "Correo: nueva factura", "confirmacion": "Correo: confirmación de pago",
    "avisocorte": "Correo: aviso de corte", "avisopantalla": "Aviso de pago en pantalla", "newuser": "Correo: bienvenida",
    "newsoporte": "Correo: nuevo ticket", "replysoporte": "Correo: respuesta de ticket", "ticketdesignado": "Correo: ticket asignado",
    "avisosms": "Recordatorio de pago #1", "avisosms2": "Recordatorio de pago #2", "avisosms3": "Recordatorio de pago #3",
    "smsnotificacion": "SMS recordatorio #1", "smsnotificacion2": "SMS recordatorio #2", "smsnotificacion3": "SMS recordatorio #3",
    "smsfactura": "SMS nueva factura", "smscorte": "SMS de corte", "smsbienvenida": "SMS bienvenida",
    "smsconfirmapago": "SMS confirmación de pago", "smsreconexion": "SMS servicio reconectado", "instalacion": "Hoja de instalación", "contrato": "Contrato",
    "printsoporte": "Impresión de ticket de soporte", "publicidad": "Anuncio", "email": "Correo libre",
    "downnodo": "Alerta: router desconectado", "upnodo": "Aviso: router conectado", "downemisor": "Alerta: emisor caído",
    "upemisor": "Aviso: emisor en línea", "sms_nodo_caido": "SMS router caído", "sms_nodo_conectado": "SMS router conectado",
    "sms_emisor_caido": "SMS emisor caído", "sms_emisor_conectado": "SMS emisor conectado",
    "tlnotificacion": "Telegram recordatorio", "tlfactura": "Telegram nueva factura", "change_wifi_onu": "Cambio WiFi ONU",
    "afip": "Factura AFIP (no aplica)", "dian": "Factura DIAN (no aplica)",
}


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""), **ctx)


# ---------------------------------------------------------------- número a letras
_U = ["", "UNO", "DOS", "TRES", "CUATRO", "CINCO", "SEIS", "SIETE", "OCHO", "NUEVE", "DIEZ", "ONCE", "DOCE", "TRECE",
      "CATORCE", "QUINCE", "DIECISEIS", "DIECISIETE", "DIECIOCHO", "DIECINUEVE", "VEINTE", "VEINTIUNO", "VEINTIDOS",
      "VEINTITRES", "VEINTICUATRO", "VEINTICINCO", "VEINTISEIS", "VEINTISIETE", "VEINTIOCHO", "VEINTINUEVE"]
_D = ["", "", "", "TREINTA", "CUARENTA", "CINCUENTA", "SESENTA", "SETENTA", "OCHENTA", "NOVENTA"]
_C = ["", "CIENTO", "DOSCIENTOS", "TRESCIENTOS", "CUATROCIENTOS", "QUINIENTOS", "SEISCIENTOS", "SETECIENTOS",
      "OCHOCIENTOS", "NOVECIENTOS"]


def _cientos(n):
    if n == 100:
        return "CIEN"
    c, r_ = divmod(n, 100)
    out = [_C[c]] if c else []
    if r_ < 30:
        out.append(_U[r_])
    else:
        d, u = divmod(r_, 10)
        out.append(_D[d] + (f" Y {_U[u]}" if u else ""))
    return " ".join(x for x in out if x)


def letras(monto) -> str:
    monto = Decimal(str(monto or 0)).quantize(Decimal("0.01"))
    entero, cent = int(monto), int((monto - int(monto)) * 100)
    if entero == 0:
        txt = "CERO"
    else:
        mil, resto = divmod(entero, 1000)
        partes = []
        if mil:
            partes.append("MIL" if mil == 1 else f"{_cientos(mil)} MIL")
        if resto:
            partes.append(_cientos(resto))
        txt = " ".join(partes)
    moneda = (ajustes_leer(["moneda_letra"]).get("moneda_letra") or "SOLES").upper()
    if moneda == "SOL":
        moneda = "SOLES"
    return f"{txt} CON {cent:02d}/100 {moneda}"


# ---------------------------------------------------------------- render
def _fecha(v):
    if not v or str(v).startswith("0000"):
        return ""
    return v.strftime("%d/%m/%Y") if hasattr(v, "strftime") else str(v)


def limpiar(h: str) -> str:
    """Algunas plantillas de MikroWISP están guardadas con el HTML escapado (&lt;div…)."""
    h = (h or "").replace("\\n", "\n").replace("\\t", "\t")
    if "&lt;" in h[:400] and "<" not in h[:400]:
        h = _html.unescape(h)
    return h


def render(plantilla_html: str, datos: dict) -> str:
    out = limpiar(plantilla_html)
    out = out.replace('src="images/', 'src="/static/images/').replace("src='images/", "src='/static/images/")
    out = re.sub(r"<barcode[^>]*>\s*</barcode>", "", out)
    for clave in ("items", "items2", "items3", "itempos"):
        if clave in datos:
            out = re.sub(r"<tr>\s*<td>\s*\{" + clave + r"\}\s*</td>\s*</tr>", datos[clave], out)
    return re.sub(r"\{([a-zA-Z0-9_]+)\}", lambda m: str(datos.get(m.group(1), m.group(0))), out)


def datos_factura(fid: int) -> dict:
    f = fila("SELECT f.*, u.nombre, u.cedula, u.direccion_principal, u.telefono, u.movil, u.codigo, u.id uid "
             "FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=fid)
    if not f:
        raise ValueError("Factura no encontrada")
    emp = ajustes_leer(["nombre_empresa", "direccion_empresa", "telefono_empresa", "ruc_empresa", "url_portal"])
    items = filas("SELECT descripcion, cantidad, impuesto, unidades FROM facturaitems WHERE idfactura=:i ORDER BY id", i=fid)
    pagos = filas("SELECT o.fecha_pago, o.cobrado, o.forma_pago, o.transaccion, l.username FROM operaciones o "
                  "LEFT JOIN login l ON l.id=o.operador WHERE o.nfactura=:i ORDER BY o.id", i=fid)
    esc = _html.escape
    fila5 = "".join(f"<tr><td>{esc(i['descripcion'] or '')}</td><td align='right'>S/. {Decimal(i['cantidad']):,.2f}</td>"
                    f"<td align='center'>{Decimal(i['impuesto'] or 0):.0f}</td><td align='center'>{int(i['unidades'] or 1)}</td>"
                    f"<td align='right'>S/. {Decimal(i['cantidad']) * int(i['unidades'] or 1):,.2f}</td></tr>" for i in items)
    fila2 = "".join(f"<tr><td>{esc(i['descripcion'] or '')}</td><td align='right'>S/. {Decimal(i['cantidad']):,.2f}</td></tr>"
                    for i in items)
    fila1 = "".join(f"<tr><td>{esc(i['descripcion'] or '')}</td></tr>" for i in items)
    pos = "<br>".join(f"{esc(i['descripcion'] or '')} &nbsp; S/. {Decimal(i['cantidad']):,.2f}" for i in items)
    ops = "".join(f"<div>Pago {_fecha(p['fecha_pago'])} · {esc(p['forma_pago'] or '')} · Op. {esc(p['transaccion'] or '')} · "
                  f"S/. {Decimal(p['cobrado']):,.2f}</div>" for p in pagos)
    total = Decimal(f["total"] or 0)
    cobrado = Decimal(f["cobrado"] or 0)
    ultimo = pagos[-1] if pagos else {}
    return {
        "nombre_empresa": emp["nombre_empresa"], "direccion_empresa": emp["direccion_empresa"],
        "telefono_empresa": emp["telefono_empresa"], "ruc_empresa": emp["ruc_empresa"], "url_portal": emp["url_portal"],
        "url_logo": "/logo/factura",
        "nombre_cliente": esc(f["nombre"] or ""), "cedula_cliente": f["cedula"] or "", "id_cliente": int(f["uid"]),
        "codigo_cliente": int(f["uid"]), "direccion_principal_cliente": esc(f["direccion_principal"] or ""),
        "telefono_cliente": f["telefono"] or "", "movil_cliente": f["movil"] or "",
        "nfactura": f"{int(f['id']):08d}", "nrecibo": f"{int(f['legal'] or 0) or int(f['id'])}", "barcode": f"{int(f['id']):08d}",
        "emitido": _fecha(f["emitido"]), "vencimiento": _fecha(f["vencimiento"]), "fecha": _fecha(f["pago"]) or _fecha(f["emitido"]),
        "fecha_pagado": _fecha(f["pago"]), "fecha_impresion": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "corte": _fecha(f["vencimiento"]), "estado": (f["estado"] or "").upper(),
        "subtotal": f"S/. {Decimal(f['sub_total'] or 0):,.2f}", "impuesto": f"S/. {Decimal(f['iva_igv'] or 0):,.2f}",
        "descuento": "S/. 0.00", "otro_impuesto_1": "", "otro_impuesto_2": "", "otro_impuesto_3": "",
        "total": f"S/. {total:,.2f}", "cobrado": f"S/. {cobrado:,.2f}", "total_pagado": f"S/. {cobrado:,.2f}",
        "saldo": f"S/. {max(total - cobrado, Decimal(0)):,.2f}", "total_letras": letras(total),
        "forma_pago": ultimo.get("forma_pago", "") or (f["forma"] or ""), "transaccion": ultimo.get("transaccion", ""),
        "operador": ultimo.get("username", "") or "",
        "items": fila5, "items2": fila2, "items3": fila1, "itempos": pos, "operaciones": ops,
        "mensaje_personalizado": _msj(int(f["uid"])),
    }


def _msj(cid: int) -> str:
    from .mensajes_factura import para_cliente
    try:
        return para_cliente(cid)
    except Exception:  # noqa: BLE001
        return ""


def _hoja(p) -> str:
    """Tamaño de página CSS a partir de tamano/posicion/ancho/alto de MikroWISP."""
    t = (p.get("tamano") or "A4").strip().upper()
    if t in ("80", "58"):
        return f"{t}mm {int(p.get('alto') or 0) or 297}mm"
    if t in ("0", ""):
        an, al = int(p.get("ancho") or 0), int(p.get("alto") or 0)
        return f"{an}mm {al or 297}mm" if an else "A4"
    return t + (" landscape" if (p.get("posicion") or "") == "-L" else "")


def formato(tipo: str) -> dict | None:
    """Plantilla MikroWISP de ese tipo, o la copia suya marcada «en uso» en Ajustes > Editor plantillas."""
    from . import diseno
    p = fila("SELECT id, html, asuntofactura, tamano, posicion, ancho, alto FROM formatos WHERE tipoaviso=:t ORDER BY id LIMIT 1", t=tipo)
    a = diseno.activa(_CLAVE_MW.get(tipo, tipo))
    if a.isdigit() and int(a):
        v = diseno.version(int(a))
        if v and v["motor"] == "mw":
            p = {**(p or {}), "html": v["html"], "asuntofactura": v["asunto"] or (p or {}).get("asuntofactura") or ""}
    return p


def _imprimir(tipo: str, fid: int):
    p = formato(tipo)
    if not p:
        return HTMLResponse(f"No existe la plantilla '{tipo}'. Créala en Ajustes > Editor plantillas.", status_code=404)
    datos = datos_factura(fid)
    if tipo == "recibo":  # el recibo tiene solo Descripción y Precio
        datos["items"] = datos["items2"]
    cuerpo = render(p["html"], datos)
    page = _hoja(p)
    barra = ('<div class="noprint" style="position:fixed;top:8px;right:8px;z-index:9;font-family:Arial">'
             '<button onclick="window.print()" style="padding:8px 14px;background:#2f6fd6;color:#fff;border:0;'
             'border-radius:4px;cursor:pointer">Imprimir / Guardar PDF</button></div>')
    estilo = f"<style>@page{{size:{page};margin:8mm}}@media print{{.noprint{{display:none}}}}</style>"
    if "</head>" in cuerpo:
        cuerpo = cuerpo.replace("</head>", estilo + "</head>", 1)
    else:
        cuerpo = estilo + cuerpo
    return HTMLResponse(cuerpo.replace("<body>", "<body>" + barra, 1) if "<body>" in cuerpo else barra + cuerpo)


def _moderno_activo(clave: str = "recibo") -> bool:
    from .diseno import es_moderno
    return es_moderno(clave)


def _moderno(request, clave: str = "recibo") -> bool:
    if request.query_params.get("plantilla") == "mikrowisp":
        return False
    return _moderno_activo(clave)


@r.get("/facturas/{fid:int}/pdf")
def factura_pdf(request: Request, fid: int):
    from .pdf import como_pdf
    if _moderno(request, "factura"):
        from .diseno import recibo
        return como_pdf(request, recibo(request, fid, "factura"), f"Comprobante Nº {fid:08d}")
    return como_pdf(request, _imprimir("factura", fid), f"Comprobante Nº {fid:08d}")


@r.get("/facturas/{fid:int}/recibo")
def recibo_pdf(request: Request, fid: int):
    from .pdf import como_pdf
    if _moderno(request):
        from .diseno import recibo
        return como_pdf(request, recibo(request, fid), f"Recibo Nº {fid:08d}")
    return como_pdf(request, _imprimir("recibo", fid), f"Recibo Nº {fid:08d}")


@r.get("/facturas/{fid:int}/ticket")
def ticket_pos(request: Request, fid: int):
    from .pdf import como_pdf
    return como_pdf(request, _imprimir("recibopos", fid), f"Ticket Nº {fid:08d}")


# ---------------------------------------------------------------- Editor de plantillas
# Pestañas y tarjetas iguales a MikroWISP (Ajustes > Editor plantillas)
PESTANAS = [
    ("doc", "fa-regular fa-file-pdf", "Plantillas Documentos", [
        ("factura", "FACTURA"), ("recibo", "RECIBO"), ("recibopos", "RECIBO POS"),
        ("instalacion", "HOJA INSTALACIÓN"), ("printsoporte", "IMPRESÍON TICKET"), ("contrato", None)]),
    ("correo", "fa-regular fa-envelope", "Plantillas Correos", [
        ("avisosms", "AVISO PAGO 1"), ("avisosms2", "AVISO PAGO 2"), ("avisosms3", "AVISO PAGO 3"),
        ("confirmacion", "CONFIRMACIÓN PAGO"), ("newfactura", "FACTURA GENERADA"), ("newuser", "BIENVENIDA"),
        ("newsoporte", "TICKET SOPORTE"), ("replysoporte", "RESPUESTA TICKET SOPORTE"), ("ticketdesignado", "TICKET DESIGNADO"),
        ("downnodo", "CAÍDA ROUTER"), ("upnodo", "ROUTER CONECTADO"), ("downemisor", "CAÍDA EMISOR"),
        ("upemisor", "EMISOR CONECTADO"), ("reconexion", "SERVICIO RECONECTADO"), ("email", None)]),
    ("sms", "fa-regular fa-comments", "Plantillas SMS/Telegram", [
        ("smsnotificacion", "AVISO PAGO SMS 1"), ("smsnotificacion2", "AVISO PAGO SMS 2"), ("smsnotificacion3", "AVISO PAGO SMS 3"),
        ("tlnotificacion", "AVISO PAGO <small>(1,2,3)</small>"), ("smsfactura", "NUEVA FACTURA GENERADA"),
        ("tlfactura", "NUEVA FACTURA GENERADA"), ("smscorte", "SMS CORTE SERVICIO"), ("smsbienvenida", "SMS BIENVENIDA"),
        ("sms_emisor_caido", "SMS EMISOR CAIDO"), ("sms_emisor_conectado", "SMS EMISOR CONECTADO"),
        ("sms_nodo_caido", "SMS ROUTER CAIDO"), ("sms_nodo_conectado", "SMS ROUTER CONECTADO"),
        ("smsconfirmapago", "SMS CONFIRMACIÓN PAGO"), ("smsreconexion", "SMS SERVICIO RECONECTADO"), ("change_wifi_onu", "SMS CAMBIO WIFI")]),
    ("avisos", "fa-regular fa-bell", "Avisos", [("avisocorte", "AVISO CORTE"), ("avisopantalla", "AVISO PANTALLA")]),
]
HOJAS = ["A4", "A5", "A6", "A7", "A8", "A9", "A10", "LETTER", "LEGAL", "EXECUTIVE", "FOLIO"] + \
        [f"{l}{n}" for l in "BC" for n in range(0, 11)]


def _cat(tipo: str) -> str:
    for k, _, _, items in PESTANAS:
        if any(t == tipo for t, _ in items):
            return k
    return "doc"


@r.get("/ajustes/plantillas-formatos")
def lista(request: Request):
    from . import diseno
    moderno = _moderno_activo()
    todas = filas("SELECT id, tipoaviso, asuntofactura FROM formatos ORDER BY id")
    por_tipo = {}
    for x in todas:
        por_tipo.setdefault(x["tipoaviso"], []).append(x)
    tabs = []
    for k, ic, titulo, items in PESTANAS:
        cards = []
        for tipo, et in items:
            regs = por_tipo.get(tipo, [])
            if et is None:  # contrato / correos libres: una tarjeta por registro
                cards += [{"id": x["id"], "titulo": _html.escape(x["asuntofactura"] or tipo.upper()), "tipo": tipo,
                           "borrable": True} for x in regs]
            elif regs:
                cards.append({"id": regs[0]["id"], "titulo": et, "tipo": tipo, "borrable": False})
        # cada plantilla fija lleva un combo de versiones: MikroWISP (original), Moderno (si existe), las nuevas y «+ Nuevo»
        for i, c in enumerate(cards):
            if c["tipo"] not in FIJOS:
                continue
            clave = _CLAVE_MW.get(c["tipo"], c["tipo"])
            act = diseno.activa(clave)
            ops = [{"v": "mikrowisp", "nombre": "MikroWISP (original)", "vista": f"/ajustes/plantillas-formatos/{c['id']}/vista",
                    "editor": f"/ajustes/plantillas-formatos/{c['id']}", "usar": f"/ajustes/plantillas-modernas/{clave}/mikrowisp/usar",
                    "en_uso": act == "mikrowisp", "borrar": ""}]
            vers = ([{"id": 0, "nombre": "Moderno Inventa ISP (original)", "motor": "jinja"}] if clave in MODERNAS else []) + diseno.versiones(clave)
            for v in vers:
                base = f"/ajustes/plantillas-modernas/{clave}/{v['id']}" if v["motor"] == "jinja" else f"/ajustes/plantillas-copias/{v['id']}"
                ops.append({"v": str(v["id"]), "nombre": v["nombre"], "vista": base + "/vista", "editor": base,
                            "usar": f"/ajustes/plantillas-modernas/{clave}/{v['id']}/usar", "en_uso": act == str(v["id"]),
                            "borrar": f"/ajustes/plantillas-modernas/{clave}/{v['id']}/eliminar" if v["id"] else ""})
            cards[i] = {"grupo": clave, "titulo": c["titulo"], "opciones": ops, "sel": next((o for o in ops if o["en_uso"]), ops[0]),
                        "sms": k == "sms"}
        modernas = []
        tabs.append({"k": k, "icono": ic, "titulo": titulo, "cards": modernas + cards})
    return _pagina(request, "plantillas.html", tabs=tabs, activa=request.query_params.get("tab", "doc"), moderno=moderno)


VARIABLES = ["nombre_cliente", "cedula_cliente", "id_cliente", "direccion_principal_cliente", "movil_cliente",
             "telefono_cliente", "nfactura", "nrecibo", "emitido", "vencimiento", "fecha", "fecha_pagado", "corte",
             "subtotal", "impuesto", "total", "cobrado", "saldo", "total_letras", "forma_pago", "transaccion",
             "operador", "items", "items2", "items3", "itempos", "operaciones", "nombre_empresa", "ruc_empresa",
             "direccion_empresa", "telefono_empresa", "url_portal", "url_logo"]


def _muestra():
    m = fila("SELECT id FROM facturas WHERE estado='pagado' ORDER BY id DESC LIMIT 1")
    return datos_factura(int(m["id"])) if m else {}


@r.post("/ajustes/plantillas-formatos/{pid:int}/vista-sms")
async def vista_sms(request: Request, pid: int):
    """Vista previa en vivo del SMS/Telegram que se está escribiendo (sin guardar), con datos de una factura real."""
    from fastapi.responses import JSONResponse
    f = await request.form()
    d = _muestra()
    return JSONResponse({"texto": render(str(f.get("texto") or ""), d), "cliente": _html.unescape(str(d.get("nombre_cliente") or ""))})


@r.get("/ajustes/plantillas-formatos/{pid:int}/vista")
def vista(pid: int):
    p = fila("SELECT tipoaviso, html FROM formatos WHERE id=:i", i=pid)
    if not p:
        return HTMLResponse("No existe", status_code=404)
    if _cat(p["tipoaviso"]) == "sms":
        return HTMLResponse(f'<pre style="font-family:Arial;white-space:pre-wrap;padding:12px">{_html.escape(render(p["html"], _muestra()))}</pre>')
    d = _muestra()
    if p["tipoaviso"] == "recibo":
        d["items"] = d.get("items2", "")
    out = render(p["html"], d)
    if p["tipoaviso"] in ("factura", "recibo") and _moderno_activo(p["tipoaviso"]):
        out = ('<div style="background:#fff4d6;border:1px solid #f0c36d;color:#7a5600;font:13px Arial;padding:8px 12px">'
               'Formato heredado de MikroWISP (inactivo). Los recibos se imprimen y envían con el <b>diseño moderno</b>: '
               'elige o crea el formato en uso en Ajustes edítalo en la tarjeta «RECIBO MODERNO».gt; Editor plantillas.</div>') + out
    return HTMLResponse(out)


@r.get("/ajustes/plantillas-formatos/{pid:int}")
def editar(request: Request, pid: int):
    p = fila("SELECT * FROM formatos WHERE id=:i", i=pid)
    if not p:
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    tipo = p["tipoaviso"]
    cat = _cat(tipo)
    if tipo in ("recibopos", "recibopos80"):
        hojas = [("80", "80 MM"), ("58", "58 MM"), ("0", "Ancho Personalizado")]
    else:
        hojas = [(h, h) for h in HOJAS] + [("0", "Personalizado")]
    return _pagina(request, "plantilla_editor.html", p=p, cat=cat, html_inicial=limpiar(p["html"]), hojas=hojas,
                   variables=VARIABLES, nombre_pl=NOMBRES.get(tipo, tipo),
                   con_nombre=tipo in ("contrato", "email") or cat in ("correo", "sms"),
                   con_hoja=cat == "doc", con_orient=cat == "doc" and tipo not in ("dian",))


@r.post("/ajustes/plantillas-formatos/{pid:int}")
async def guardar(request: Request, pid: int):
    form = await request.form()
    m = "modal=1&" if request.query_params.get("modal") == "1" else ""
    p = fila("SELECT * FROM formatos WHERE id=:i", i=pid)
    if not p:
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    d = {"h": form.get("html", ""), "a": (form.get("asunto") if form.get("asunto") is not None else p["asuntofactura"] or "")[:120],
         "t": form.get("tamano", p["tamano"]) or "", "po": form.get("posicion", p["posicion"]) or "",
         "an": int(form.get("ancho") or p["ancho"] or 0), "al": int(form.get("alto") or p["alto"] or 0)}
    with engine.begin() as c:
        if form.get("nueva") and p["tipoaviso"] in ("contrato", "email"):
            nid = c.execute(text("INSERT INTO formatos (html, tipoaviso, asuntofactura, tamano, ancho, alto, posicion, descripcion) "
                                 "VALUES (:h, :tipo, :a, :t, :an, :al, :po, '')"), {**d, "tipo": p["tipoaviso"]}).lastrowid
            return RedirectResponse(f"/ajustes/plantillas-formatos/{nid}?{m}ok=" + quote("Nueva plantilla creada"), status_code=303)
        c.execute(text("UPDATE formatos SET html=:h, asuntofactura=:a, tamano=:t, posicion=:po, ancho=:an, alto=:al WHERE id=:i"),
                  {**d, "i": pid})
    return RedirectResponse(f"/ajustes/plantillas-formatos/{pid}?{m}ok=" + quote("Plantilla guardada"), status_code=303)


@r.post("/ajustes/plantillas-formatos/{pid:int}/eliminar")
def eliminar(pid: int):
    p = fila("SELECT tipoaviso FROM formatos WHERE id=:i", i=pid)
    if p and p["tipoaviso"] in ("contrato", "email") and \
            (fila("SELECT COUNT(*) n FROM formatos WHERE tipoaviso=:t", t=p["tipoaviso"])["n"] > 1 or p["tipoaviso"] == "email"):
        with engine.begin() as c:
            c.execute(text("DELETE FROM formatos WHERE id=:i"), {"i": pid})
        return RedirectResponse(f"/ajustes/plantillas-formatos?tab={_cat(p['tipoaviso'])}&ok=" + quote("Plantilla eliminada"), status_code=303)
    return RedirectResponse("/ajustes/plantillas-formatos?error=" + quote("Esta plantilla no se puede eliminar"), status_code=303)


# ---------------------------------------------------------------- Herramientas de Facturas (descarga masiva) y Resumen de transacciones
from .crud import Campo  # noqa: E402


def _herr_rango(clave: str):
    hoy = date.today()
    ini = hoy.replace(day=1)
    if clave == "anterior":
        fin = ini - timedelta(days=1)
        return fin.replace(day=1), fin
    if clave == "hoy":
        return hoy, hoy
    if clave == "todo":
        return date(2000, 1, 1), date(2100, 1, 1)
    return ini, (ini + timedelta(days=32)).replace(day=1) - timedelta(days=1)


def _herr_ids(f) -> list[int]:
    d, h = _herr_rango(f.get("venc") or "mes")
    cond, p = ["f.vencimiento BETWEEN :d AND :h"], {"d": d, "h": h}
    if f.get("statef"):
        cond.append("f.estado=:e"); p["e"] = f.get("statef")
    if int(f.get("nodo") or 0):
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=f.idcliente AND s.nodo=:n)"); p["n"] = int(f.get("nodo"))
    return [int(x["id"]) for x in filas(f"SELECT f.id FROM facturas f WHERE {' AND '.join(cond)} ORDER BY f.id LIMIT 3000", **p)]


@r.get("/facturas/herramientas")
def herramientas(request: Request):
    """Herramientas Facturas (ventana chica como MikroWISP): Descargar o enviar por Email las facturas filtradas."""
    pops = [("0", "Cualquiera")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    return _pagina(request, "herramientas_facturas.html", titulo="Herramientas Facturas", pops=pops)


@r.post("/facturas/herramientas/email")
async def herramientas_email(request: Request):
    """Deja en la cola de correos (pendiente, sin envío real) el aviso de cada factura filtrada a su cliente."""
    from .diseno import correo_html
    from .envio_correo import activo as _envio_on
    f = await request.form()
    ids = _herr_ids(f)
    remitente = fila("SELECT value FROM tblconfiguration WHERE setting='correo_factura'") or {}
    hechos = sin = 0
    with engine.begin() as c:
        for fid in ids:
            u = fila("SELECT u.id, u.correo FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.id=:i", i=fid) or {}
            if not (u.get("correo") or "").strip():
                sin += 1
                continue
            asunto, cuerpo = correo_html(fid, "factura")
            c.execute(text("INSERT INTO mail (userid, asunto, cuerpo, adjunto, enviado, estado, mailremitente, maildestino, log, pdfpayu, facturaid) "
                           "VALUES (:u, :a, :b, 'factura', NOW(), 'pendiente', :r, :d, 'En cola', '', :f)"),
                      {"u": u["id"], "a": asunto[:250], "b": cuerpo, "r": remitente.get("value") or "", "d": u["correo"].strip(), "f": fid})
            hechos += 1
    return _pagina(request, "herramientas_facturas.html", titulo="Herramientas Facturas", pops=[], resultado=
                   f"{hechos} correos en cola" + (": salen en unos minutos, con el PDF de la factura." if _envio_on() else " como PENDIENTE (el envío de correos está apagado en Ajustes).")
                   + (f" {sin} clientes no tienen correo." if sin else "") if ids else "No hay facturas con esos filtros.")


@r.post("/facturas/herramientas/descargar")
async def herramientas_descargar(request: Request):
    f = await request.form()
    ids = _herr_ids(f)[:500]
    pl = formato("factura")
    if not ids or not pl:
        return HTMLResponse("<p style='font-family:Arial;padding:20px'>No hay facturas con esos filtros.</p>")
    partes = []
    for fid in ids:
        h = render(pl["html"], datos_factura(fid))
        m = re.search(r"<body[^>]*>(.*)</body>", h, re.S | re.I)
        partes.append(f'<div class="hoja">{m.group(1) if m else h}</div>')
    cab = re.search(r"<head[^>]*>(.*?)</head>", limpiar(pl["html"]), re.S | re.I)
    est = (f"<style>@page{{size:{_hoja(pl)};margin:8mm}}.hoja{{page-break-after:always}}@media print{{.noprint{{display:none}}}}</style>")
    barra = ('<div class="noprint" style="position:fixed;top:8px;right:8px;z-index:9;font-family:Arial"><b>' + str(len(ids)) + ' facturas</b> '
             '<button onclick="window.print()" style="padding:8px 14px;background:#2f6fd6;color:#fff;border:0;border-radius:4px;cursor:pointer">'
             'Imprimir / Guardar PDF</button></div>')
    return HTMLResponse(f"<html><head>{cab.group(1) if cab else ''}{est}</head><body>{barra}{''.join(partes)}</body></html>")


@r.get("/transacciones/resumen")
def transacciones_resumen(desde: str = "", hasta: str = "", forma: str = "", operador: int = 0, pop: int = 0, zona: int = 0,
                          hdesde: str = "00:00", hhasta: str = "23:59"):
    """Resumen PDF (Reporte de Transacciones) con el formato de MikroWISP: hoja horizontal, 15 columnas, numeración de página."""
    hoy = date.today()
    desde, hasta = desde or hoy.replace(day=1).isoformat(), hasta or hoy.isoformat()
    cond, p = ["o.fecha_pago >= :d", "o.fecha_pago < DATE_ADD(:h, INTERVAL 1 DAY)"], {"d": desde, "h": hasta}
    if (hdesde or "00:00") > "00:00" or (hhasta or "23:59") < "23:59":
        cond.append("TIME(o.fecha_pago) BETWEEN :hd AND :hh"); p.update(hd=(hdesde or "00:00") + ":00", hh=(hhasta or "23:59") + ":59")
    if forma:
        cond.append("o.forma_pago=:fo"); p["fo"] = forma
    if operador:
        cond.append("o.operador=:op"); p["op"] = operador
    if pop:
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=o.idcliente AND s.nodo=:pop)"); p["pop"] = pop
    if zona:
        cond.append("EXISTS (SELECT 1 FROM tblavisouser a WHERE a.cliente=o.idcliente AND a.zona=:z)"); p["z"] = zona
    w = " AND ".join(cond)
    lista = filas(f"SELECT o.id, o.fecha_pago, o.nfactura, o.forma_pago, o.cobrado, o.comision, o.meses, o.descripcion_pago, f.legal, f.saldo, "
                  f"u.nombre, u.cedula, l.username operador, "
                  f"(SELECT GROUP_CONCAT(DISTINCT p2.plan SEPARATOR '<br>') FROM tblservicios s2 JOIN perfiles p2 ON p2.id=s2.idperfil WHERE s2.idcliente=o.idcliente) plan, "
                  f"(SELECT GROUP_CONCAT(DISTINCT sv.nodo SEPARATOR '<br>') FROM tblservicios s3 JOIN server sv ON sv.id=s3.nodo WHERE s3.idcliente=o.idcliente) router "
                  f"FROM operaciones o JOIN usuarios u ON u.id=o.idcliente LEFT JOIN facturas f ON f.id=o.nfactura LEFT JOIN login l ON l.id=o.operador "
                  f"WHERE {w} ORDER BY o.fecha_pago DESC", **p)
    esc = _html.escape
    meses = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]

    def largo(t):
        d = date.fromisoformat(t)
        return f"{d.day} de {meses[d.month - 1]} del {d.year}"
    s_ = lambda v: f"S/. {Decimal(v or 0):,.2f}"  # noqa: E731
    filas_ = [f"<tr><td>{esc(x['nombre'] or '')}</td><td>{x['fecha_pago'].strftime('%d/%m/%Y %H:%M:%S') if hasattr(x['fecha_pago'], 'strftime') else x['fecha_pago']}</td>"
              f"<td>{s_(x['cobrado'])}</td><td>{s_(x['comision'])}</td><td>{s_(Decimal(x['cobrado'] or 0) - Decimal(x['comision'] or 0))}</td>"
              f"<td class=c>{x['meses'] or 1}</td><td class=c>{int(x['nfactura'] or 0)}</td><td class=c>{int(x['legal'] or 0) or ''}</td><td>{esc(x['cedula'] or '')}</td>"
              f"<td>{x['plan'] or ''}</td><td>{s_(x['saldo'])}</td><td>{x['router'] or ''}</td><td>{esc(x['operador'] or '')}</td>"
              f"<td>{esc(x['descripcion_pago'] or '')}</td><td>{esc(x['forma_pago'] or '')}</td></tr>" for x in lista]
    por = 55
    paginas = [filas_[i:i + por] for i in range(0, len(filas_), por)] or [[]]
    cab = ("<tr><th>Cliente</th><th>Fecha Pago</th><th>Cobrado</th><th>Comisión</th><th>Neto</th><th>Meses</th><th>ID Factura</th><th>N°Legal</th>"
           "<th>Cédula</th><th>Plan</th><th>Saldo</th><th>Router</th><th>Operador</th><th>Detalles</th><th>F.Pago</th></tr>")
    hojas = "".join(f'<div class="hoja"><div class="tit"><span>Reporte de Transacciones</span><span>Desde {largo(desde)} hasta {largo(hasta)}</span>'
                    f'<span>{i + 1} / {len(paginas)}</span></div><table>{cab}{"".join(pg)}</table></div>' for i, pg in enumerate(paginas))
    return HTMLResponse(f"""<html><head><meta charset="utf-8"><title>Reporte Transacciones</title><style>@page{{size:A4 landscape;margin:10mm}}
body{{font-family:'Times New Roman',serif;font-size:9px;margin:0;background:#525659}}.hoja{{background:#fff;width:277mm;min-height:190mm;margin:10px auto;padding:8mm;page-break-after:always;box-sizing:content-box}}
.tit{{display:flex;justify-content:space-between;border:2px solid #000;padding:3px 4px;font-weight:bold;font-style:italic;font-size:12px;margin-bottom:8px}}
table{{border-collapse:collapse;width:100%}}th{{background:#2b2b2b;color:#fff;padding:3px;font-size:9px}}td{{padding:1px 3px;vertical-align:middle}}td.c{{text-align:center}}
tr:nth-child(odd) td{{background:#f2f2f2}}@media print{{body{{background:#fff}}.hoja{{margin:0;padding:0}}.noprint{{display:none}}}}</style></head><body>
<div class="noprint" style="position:fixed;top:8px;right:12px"><button onclick="window.print()" style="padding:8px 14px;background:#2f6fd6;color:#fff;border:0;border-radius:4px;cursor:pointer;font-family:Arial">Imprimir / Guardar PDF</button></div>
{hojas}</body></html>""")


# ---------------------------------------------------------------- formatos modernos editables (varias versiones + "en uso")
FIJOS = {t for k, _, _, items in PESTANAS for t, et in items if et is not None}

MODERNAS = {  # mw = tipoaviso de la plantilla MikroWISP equivalente
    "factura": {"titulo": "FACTURA", "tab": "doc", "tipo": "", "mw": "factura"},
    "recibo": {"titulo": "RECIBO", "tab": "doc", "tipo": "", "mw": "recibo"},
    "correo-factura": {"titulo": "FACTURA GENERADA", "tab": "correo", "tipo": "factura", "mw": "newfactura"},
    "correo-pago": {"titulo": "CONFIRMACIÓN PAGO", "tab": "correo", "tipo": "pago", "mw": "confirmacion"},
    "correo-aviso1": {"titulo": "AVISO PAGO 1", "tab": "correo", "tipo": "aviso1", "mw": "avisosms"},
    "correo-aviso2": {"titulo": "AVISO PAGO 2", "tab": "correo", "tipo": "aviso2", "mw": "avisosms2"},
    "correo-aviso3": {"titulo": "AVISO PAGO 3", "tab": "correo", "tipo": "aviso3", "mw": "avisosms3"},
    "correo-corte": {"titulo": "SERVICIO SUSPENDIDO", "tab": "correo", "tipo": "corte", "mw": "avisocorte"},
    "correo-bienvenida": {"titulo": "BIENVENIDA", "tab": "correo", "tipo": "bienvenida", "mw": "newuser"},
    "correo-reconexion": {"titulo": "SERVICIO RECONECTADO", "tab": "correo", "tipo": "reconexion", "mw": "reconexion"},
    "correo-router-caido": {"titulo": "CAÍDA ROUTER", "tab": "correo", "tipo": "router_caido", "mw": "downnodo"},
    "correo-router-conectado": {"titulo": "ROUTER CONECTADO", "tab": "correo", "tipo": "router_conectado", "mw": "upnodo"},
}
_CLAVE_MW = {m["mw"]: c for c, m in MODERNAS.items()}
_TIPO_DE = {c: m["mw"] for c, m in MODERNAS.items()}


def _tab_de(clave: str) -> str:
    return MODERNAS[clave]["tab"] if clave in MODERNAS else _cat(clave)


def _clave_valida(clave: str) -> bool:
    return clave in MODERNAS or clave in FIJOS


VARS_MODERNAS = ["f.id", "f.nombre", "f.cedula", "f.correo", "f.direccion_principal", "f.estado", "mes", "anio", "emitido", "venc", "corte",
                 "ini", "fin", "items", "plan", "total", "sub", "igv", "deuda", "pagos", "a_pagar", "pagado", "nombre_corto", "hist",
                 "qr_pago", "tipo", "a.nombre_empresa", "a.ruc_empresa", "a.pago_bcp_agente", "a.pago_yape_empresa",
                 "a.contacto_whatsapp", "a.contacto_telefonos", "a.contacto_correo", "a.url_formas_pago", "a.url_logo_correo",
                 "nodo.nombre", "nodo.ip", "nodo.fecha"]


def _muestra_moderna(clave: str) -> int:
    estado = "pagado" if clave in ("correo-pago", "correo-reconexion", "recibo", "factura") else "No pagado"
    m = fila("SELECT id FROM facturas WHERE estado=:e AND tipo=2 ORDER BY id DESC LIMIT 1", e=estado) or \
        fila("SELECT id FROM facturas ORDER BY id DESC LIMIT 1")
    return int(m["id"]) if m else 0


def _render_moderna(request, clave: str, vid: int = 0, fuente: str | None = None) -> str:
    from . import diseno
    fid = int(request.query_params.get("fid") or 0) or _muestra_moderna(clave)
    ctx = diseno.ctx_recibo(fid)
    ctx.update({"tipo": MODERNAS[clave]["tipo"], "request": request})
    ctx.setdefault("nodo", {"nombre": "Nodo Tucume", "ip": "10.10.0.1", "fecha": date.today().strftime("%d/%m/%Y") + " 08:30"})
    return diseno.render_formato(clave, ctx, fuente, vid)


def _ir_mod(request, clave, vid, clave_msg, msg):
    q = "modal=1&" if request.query_params.get("modal") == "1" else ""
    return RedirectResponse(f"/ajustes/plantillas-modernas/{clave}/{vid}?{q}{clave_msg}=" + quote(msg), status_code=303)


def _ir_lista(clave, msg, clave_msg="ok", extra=""):
    return RedirectResponse(f"/ajustes/plantillas-formatos?tab={_tab_de(clave)}{extra}&{clave_msg}=" + quote(msg), status_code=303)


def _usar(clave: str, valor: str):
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES (:c, :v) ON DUPLICATE KEY UPDATE valor=:v"),
                  {"c": "tpl_activa:" + clave, "v": valor})


@r.get("/ajustes/plantillas-modernas/{clave}/{vid:int}/vista")
def moderna_vista(request: Request, clave: str, vid: int):
    if clave not in MODERNAS:
        return HTMLResponse("No existe", status_code=404)
    return HTMLResponse(_render_moderna(request, clave, vid))


@r.post("/ajustes/plantillas-modernas/{clave}/probar")
async def moderna_probar(request: Request, clave: str):
    if clave not in MODERNAS:
        return HTMLResponse("No existe", status_code=404)
    form = await request.form()
    try:
        return HTMLResponse(_render_moderna(request, clave, 0, form.get("html") or ""))
    except Exception as e:  # noqa: BLE001  error de sintaxis Jinja: se muestra al editar
        return HTMLResponse(f'<pre style="color:#b00;font:13px Menlo,monospace;padding:14px;white-space:pre-wrap">'
                            f'Error en la plantilla:\n{_html.escape(str(e))}</pre>')


@r.get("/ajustes/plantillas-modernas/{clave}/{vid:int}")
def moderna_editar(request: Request, clave: str, vid: int):
    from . import diseno
    if clave not in MODERNAS:
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    m = MODERNAS[clave]
    v = diseno.version(vid) if vid else None
    if vid and not v:
        return _ir_lista(clave, "Ese formato ya no existe", "error")
    fuente = v["html"] if v else diseno.fuente_original(diseno.ARCHIVOS[clave])
    return _pagina(request, "plantilla_moderna.html", clave=clave, vid=vid, m=m, fuente=fuente,
                   nombre_f=v["nombre"] if v else "Original", en_uso=diseno.activa(clave) == str(vid),
                   variables=VARS_MODERNAS, asunto=diseno.correo_html(_muestra_moderna(clave), m["tipo"])[0] if m["tab"] == "correo" else "")


@r.post("/ajustes/plantillas-modernas/{clave}/{vid:int}")
async def moderna_guardar(request: Request, clave: str, vid: int):
    """Guardar cambios (solo versiones propias) o crear un formato nuevo (accion=nuevo)."""
    from . import diseno
    if clave not in MODERNAS:
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    form = await request.form()
    nuevo = form.get("accion") == "nuevo" or vid == 0
    base = diseno.version(vid) if vid else None
    fuente = form.get("html")
    if fuente is None:  # crear copia desde la lista: toma el HTML de la versión de origen
        fuente = base["html"] if base else diseno.fuente_original(diseno.ARCHIVOS[clave])
    fuente = fuente.replace("\r\n", "\n")
    nombre = (form.get("nombre") or "").strip()[:120]
    if not nombre or (nuevo and nombre == (base or {}).get("nombre", "Original")):
        nombre = f"Copia de {(base or {}).get('nombre', 'Original')}"
    try:
        _render_moderna(request, clave, 0, fuente)
    except Exception as e:  # noqa: BLE001
        return _ir_mod(request, clave, vid, "error", f"No se guardó: {e}"[:300])
    diseno.tabla()
    with engine.begin() as c:
        if nuevo:
            vid = c.execute(text("INSERT INTO iw_plantillas (clave, nombre, html) VALUES (:c, :n, :h)"),
                            {"c": clave, "n": nombre, "h": fuente}).lastrowid
            msg = "Formato nuevo creado. Márcalo «En uso» para que el sistema lo use."
        else:
            c.execute(text("UPDATE iw_plantillas SET nombre=:n, html=:h WHERE id=:i AND clave=:c"),
                      {"n": nombre, "h": fuente, "i": vid, "c": clave})
            msg = "Plantilla guardada"
    if form.get("usar"):
        _usar(clave, str(vid))
        msg = "Guardado y marcado en uso"
    return _ir_mod(request, clave, vid, "ok", msg)


@r.post("/ajustes/plantillas-modernas/{clave}/{vid}/usar")
def moderna_usar(request: Request, clave: str, vid: str):
    from . import diseno
    if not _clave_valida(clave) or not (vid.isdigit() or vid == "mikrowisp") or (vid == "0" and clave not in MODERNAS):
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    if vid.isdigit() and int(vid) and (diseno.version(int(vid)) or {}).get("clave") != clave:
        return _ir_lista(clave, "Ese formato ya no existe", "error")
    _usar(clave, vid)
    if request.query_params.get("editor") == "1":
        return _ir_mod(request, clave, vid, "ok", "Marcado en uso")
    return _ir_lista(clave, "Plantilla en uso actualizada")


@r.post("/ajustes/plantillas-modernas/{clave}/{vid:int}/eliminar")
def moderna_eliminar(clave: str, vid: int):
    from . import diseno
    if not _clave_valida(clave) or not vid:
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    diseno.tabla()
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_plantillas WHERE id=:i AND clave=:c"), {"i": vid, "c": clave})
    if diseno.activa(clave) == str(vid):
        with engine.begin() as c:  # vuelve al predeterminado
            c.execute(text("DELETE FROM iw_ajustes WHERE clave=:c"), {"c": "tpl_activa:" + clave})
        return _ir_lista(clave, "Formato eliminado; vuelve a usarse el original")
    return _ir_lista(clave, "Formato eliminado")


# ---------------------------------------------------------------- «+ Nuevo» desde el combo y copias de plantillas MikroWISP
@r.post("/ajustes/plantillas-nuevo")
async def plantilla_nueva(request: Request):
    from . import diseno
    form = await request.form()
    clave, base = form.get("clave") or "", form.get("base") or "mikrowisp"
    if not _clave_valida(clave):
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    tipo = _TIPO_DE.get(clave, clave)
    if base == "mikrowisp":
        p = fila("SELECT html, asuntofactura FROM formatos WHERE tipoaviso=:t ORDER BY id LIMIT 1", t=tipo) or {}
        motor, html, asunto, origen = "mw", p.get("html") or "", p.get("asuntofactura") or "", "MikroWISP"
    elif base == "0" and clave in MODERNAS:
        motor, html, asunto, origen = "jinja", diseno.fuente_original(diseno.ARCHIVOS[clave]), "", "Moderno"
    else:
        v = diseno.version(int(base)) if base.isdigit() else None
        if not v or v["clave"] != clave:
            return _ir_lista(clave, "No existe la plantilla de origen", "error")
        motor, html, asunto, origen = v["motor"], v["html"], v["asunto"], v["nombre"]
    nombre = (form.get("nombre") or "").strip()[:120] or f"Nueva desde {origen}"
    diseno.tabla()
    with engine.begin() as c:
        vid = c.execute(text("INSERT INTO iw_plantillas (clave, nombre, html, motor, asunto) VALUES (:c, :n, :h, :m, :a)"),
                        {"c": clave, "n": nombre, "h": html, "m": motor, "a": asunto}).lastrowid
    ed = f"/ajustes/plantillas-modernas/{clave}/{vid}" if motor == "jinja" else f"/ajustes/plantillas-copias/{vid}"
    return _ir_lista(clave, f"Plantilla «{nombre}» creada. Edítala y luego elige «Usar esta».", extra="&editar=" + quote(ed))


def _copia(vid: int):
    from . import diseno
    v = diseno.version(vid)
    if not v or v["motor"] != "mw":
        return None, None
    o = fila("SELECT * FROM formatos WHERE tipoaviso=:t ORDER BY id LIMIT 1", t=_TIPO_DE.get(v["clave"], v["clave"])) or {}
    return v, {**o, "id": vid, "tipoaviso": _TIPO_DE.get(v["clave"], v["clave"]), "html": v["html"], "asuntofactura": v["asunto"]}


@r.get("/ajustes/plantillas-copias/{vid:int}/vista")
def copia_vista(vid: int):
    v, p = _copia(vid)
    if not v:
        return HTMLResponse("No existe", status_code=404)
    d = _muestra()
    if _cat(p["tipoaviso"]) == "sms":
        return HTMLResponse(f'<pre style="font-family:Arial;white-space:pre-wrap;padding:12px">{_html.escape(render(p["html"], d))}</pre>')
    if p["tipoaviso"] == "recibo":
        d["items"] = d.get("items2", "")
    return HTMLResponse(render(p["html"], d))


@r.get("/ajustes/plantillas-copias/{vid:int}")
def copia_editar(request: Request, vid: int):
    from . import diseno
    v, p = _copia(vid)
    if not v:
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    tipo, cat = p["tipoaviso"], _cat(p["tipoaviso"])
    hojas = [("80", "80 MM"), ("58", "58 MM"), ("0", "Ancho Personalizado")] if tipo in ("recibopos", "recibopos80") else \
        [(h, h) for h in HOJAS] + [("0", "Personalizado")]
    return _pagina(request, "plantilla_editor.html", p=p, cat=cat, html_inicial=limpiar(p["html"]), hojas=hojas, variables=VARIABLES,
                   nombre_pl=f"{NOMBRES.get(tipo, tipo)} · {v['nombre']}", con_nombre=cat == "correo", con_hoja=False, con_orient=False,
                   accion_url=f"/ajustes/plantillas-copias/{vid}", nombre_version=v["nombre"],
                   en_uso=diseno.activa(v["clave"]) == str(vid))


@r.post("/ajustes/plantillas-copias/{vid:int}")
async def copia_guardar(request: Request, vid: int):
    v, p = _copia(vid)
    if not v:
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    form = await request.form()
    m = "modal=1&" if request.query_params.get("modal") == "1" else ""
    with engine.begin() as c:
        c.execute(text("UPDATE iw_plantillas SET html=:h, asunto=:a, nombre=:n WHERE id=:i"),
                  {"h": form.get("html", v["html"]), "a": (form.get("asunto") if form.get("asunto") is not None else v["asunto"])[:200],
                   "n": (form.get("nombre_version") or v["nombre"]).strip()[:120], "i": vid})
    return RedirectResponse(f"/ajustes/plantillas-copias/{vid}?{m}ok=" + quote("Plantilla guardada"), status_code=303)


def editor_en_uso(tipo: str, pid: int | None) -> str:
    """Enlace al editor de la versión EN USO de una plantilla (MikroWISP, moderna o copia), para abrirlo desde otras pantallas."""
    from . import diseno
    clave = _CLAVE_MW.get(tipo, tipo)
    act = diseno.activa(clave)
    if act.isdigit():
        vid = int(act)
        if vid == 0:
            if clave in MODERNAS:
                return f"/ajustes/plantillas-modernas/{clave}/0"
        else:
            v = diseno.version(vid)
            if v:
                return f"/ajustes/plantillas-modernas/{clave}/{vid}" if v["motor"] == "jinja" else f"/ajustes/plantillas-copias/{vid}"
    return f"/ajustes/plantillas-formatos/{pid}" if pid else "/ajustes/plantillas-formatos"
