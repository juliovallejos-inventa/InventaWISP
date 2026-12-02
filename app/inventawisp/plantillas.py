"""Plantillas (tabla `formatos`, las mismas que Inventa ya editó en MikroWISP): factura, recibo,
recibo POS, correos, SMS, avisos, contrato…

- Editor en Ajustes > Editor plantillas (HTML con vista previa en vivo y variables).
- Impresión de factura / recibo / ticket POS reemplazando las variables {…} con los datos reales.
"""
import html as _html
import re
from datetime import date, datetime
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
    "smsconfirmapago": "SMS confirmación de pago", "instalacion": "Hoja de instalación", "contrato": "Contrato",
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
        "url_logo": "/static/images/logofactura.png",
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
    }


TAMANOS = {"A4": "A4", "A5": "A5", "80": "80mm 297mm"}


def _imprimir(tipo: str, fid: int):
    p = fila("SELECT html, tamano FROM formatos WHERE tipoaviso=:t ORDER BY id LIMIT 1", t=tipo)
    if not p:
        return HTMLResponse(f"No existe la plantilla '{tipo}'. Créala en Ajustes > Editor plantillas.", status_code=404)
    datos = datos_factura(fid)
    if tipo == "recibo":  # el recibo tiene solo Descripción y Precio
        datos["items"] = datos["items2"]
    cuerpo = render(p["html"], datos)
    page = TAMANOS.get((p["tamano"] or "A4").strip(), "A4")
    barra = ('<div class="noprint" style="position:fixed;top:8px;right:8px;z-index:9;font-family:Arial">'
             '<button onclick="window.print()" style="padding:8px 14px;background:#2f6fd6;color:#fff;border:0;'
             'border-radius:4px;cursor:pointer">Imprimir / Guardar PDF</button></div>')
    estilo = f"<style>@page{{size:{page};margin:8mm}}@media print{{.noprint{{display:none}}}}</style>"
    if "</head>" in cuerpo:
        cuerpo = cuerpo.replace("</head>", estilo + "</head>", 1)
    else:
        cuerpo = estilo + cuerpo
    return HTMLResponse(cuerpo.replace("<body>", "<body>" + barra, 1) if "<body>" in cuerpo else barra + cuerpo)


@r.get("/facturas/{fid:int}/pdf")
def factura_pdf(fid: int):
    return _imprimir("factura", fid)


@r.get("/facturas/{fid:int}/recibo")
def recibo_pdf(fid: int):
    return _imprimir("recibo", fid)


@r.get("/facturas/{fid:int}/ticket")
def ticket_pos(fid: int):
    return _imprimir("recibopos", fid)


# ---------------------------------------------------------------- Editor de plantillas
@r.get("/ajustes/plantillas-formatos")
def lista(request: Request):
    lista_ = filas("SELECT id, tipoaviso, asuntofactura, tamano, LENGTH(html) largo FROM formatos ORDER BY id")
    for x in lista_:
        x["nombre"] = NOMBRES.get(x["tipoaviso"], x["tipoaviso"])
        x["tipo"] = ("SMS" if x["tipoaviso"].startswith("sms") else "PDF" if x["tipoaviso"] in
                     ("factura", "recibo", "recibopos", "recibopos80", "instalacion", "contrato", "printsoporte") else "Correo")
    return _pagina(request, "lista.html", titulo="Editor plantillas", pk="id", filas=lista_,
                   columnas=[("id", "ID", ""), ("nombre", "Plantilla", "link"), ("tipo", "Tipo", ""),
                             ("asuntofactura", "Asunto", ""), ("tamano", "Papel", "")],
                   url_editar="/ajustes/plantillas-formatos/{id}",
                   nota="Son las mismas plantillas que usaban en MikroWISP. Las variables entre llaves, como "
                        "<b>{nombre_cliente}</b> o <b>{total}</b>, se reemplazan con los datos reales.")


VARIABLES = ["nombre_cliente", "cedula_cliente", "id_cliente", "direccion_principal_cliente", "movil_cliente",
             "telefono_cliente", "nfactura", "nrecibo", "emitido", "vencimiento", "fecha", "fecha_pagado", "corte",
             "subtotal", "impuesto", "total", "cobrado", "saldo", "total_letras", "forma_pago", "transaccion",
             "operador", "items", "items2", "items3", "itempos", "operaciones", "nombre_empresa", "ruc_empresa",
             "direccion_empresa", "telefono_empresa", "url_portal", "url_logo"]


@r.get("/ajustes/plantillas-formatos/{pid:int}")
def editar(request: Request, pid: int):
    p = fila("SELECT * FROM formatos WHERE id=:i", i=pid)
    if not p:
        return RedirectResponse("/ajustes/plantillas-formatos", status_code=303)
    muestra = fila("SELECT id FROM facturas WHERE estado='pagado' ORDER BY id DESC LIMIT 1")
    datos = datos_factura(int(muestra["id"])) if muestra else {}
    import json
    contenido = limpiar(p["html"])
    es_sms = p["tipoaviso"].startswith(("sms", "tl"))
    html = f'''
<form method="post"><div class="form-h" style="max-width:900px">
<label>Plantilla</label><div class="val">{_html.escape(NOMBRES.get(p["tipoaviso"], p["tipoaviso"]))} <small>({p["tipoaviso"]})</small></div>
<label>Asunto</label><input class="f" name="asunto" value="{_html.escape(p["asuntofactura"] or "")}">
<label>Papel</label><select class="f" name="tamano">{"".join(f'<option {"selected" if (p["tamano"] or "") == t else ""}>{t}</option>' for t in ["A4", "A5", "80", ""])}</select></div>
<div class="cols" style="margin-top:14px"><div><h3 class="subt">HTML {"(texto del SMS)" if es_sms else ""}</h3>
<textarea class="f" id="ed" name="html" style="width:100%;height:560px;font-family:monospace;font-size:12px;padding:8px">{_html.escape(contenido)}</textarea>
<p><small>Variables: {" ".join("<code style='cursor:pointer' onclick=ins(this)>{" + v + "}</code>" for v in VARIABLES)}</small></p></div>
<div><h3 class="subt">Vista previa (con una factura real)</h3><iframe id="pv" style="width:100%;height:620px;border:1px solid #d8dfe9;background:#fff"></iframe></div></div>
<div style="text-align:center;margin-top:12px"><button class="btn prim"><i class="fa-regular fa-floppy-disk"></i> Guardar cambios</button>
<a class="btn" href="/ajustes/plantillas-formatos">Volver</a></div></form>
<script>const D={json.dumps({k: str(v) for k, v in datos.items()})};
function pv(){{let h=document.getElementById('ed').value.replace(/src="images\\//g,'src="/static/images/');
for(const k of ['items','items2','items3','itempos']){{h=h.replace(new RegExp('<tr>\\\\s*<td>\\\\s*\\\\{{'+k+'\\\\}}\\\\s*</td>\\\\s*</tr>','g'),D[k]||'')}}
h=h.replace(/\\{{([a-zA-Z0-9_]+)\\}}/g,(m,k)=>D[k]!==undefined?D[k]:m);document.getElementById('pv').srcdoc=h}}
function ins(el){{const t=document.getElementById('ed');const s=t.selectionStart;t.value=t.value.slice(0,s)+el.innerText+t.value.slice(t.selectionEnd);pv()}}
document.getElementById('ed').addEventListener('input',pv);pv();</script>'''
    return _pagina(request, "lista.html", titulo="Editar plantilla", pk="x", filas=[], columnas=[], pie=html)


@r.post("/ajustes/plantillas-formatos/{pid:int}")
async def guardar(request: Request, pid: int):
    form = await request.form()
    with engine.begin() as c:
        c.execute(text("UPDATE formatos SET html=:h, asuntofactura=:a, tamano=:t WHERE id=:i"),
                  {"h": form.get("html", ""), "a": (form.get("asunto") or "")[:120], "t": form.get("tamano", "A4"), "i": pid})
    return RedirectResponse(f"/ajustes/plantillas-formatos/{pid}?ok=" + quote("Plantilla guardada"), status_code=303)
