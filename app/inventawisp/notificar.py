"""Avisos automáticos a clientes por canal (Julio, 20/12): Mensajeria › Configuración de mensajes.

Se amarra a la ficha del cliente (Notificaciones): «Aviso nueva factura» decide la factura y la bienvenida;
«Recordatorios de pago» decide recordatorios, suspensión, reconexión y confirmación de pago.
- «Correo» y «Telegram» de la ficha: sale por ese canal solo lo marcado en su columna.
- «SMS» de la ficha = celular: cada mensaje sale por el lado SMS (Gateway Genérico), el lado WhatsApp
  (Chatwoot · inventaBOT) o los dos, según lo marcado.

Todo queda en cola (smsmensajes: proveedor 3 = SMS, 12 = WhatsApp, 20 = Telegram; mail para correo) y se anota en
iw_msg_envios, que impide repetir el mismo aviso (tipo + cliente + referencia + canal).
Interruptor general: iw_ajustes 'notif_auto' (apagado por defecto). Con 'notif_prueba_movil' / 'notif_prueba_correo'
todo lo que iría al cliente va a ese número / correo (modo prueba).
Los avisos automáticos al celular y Telegram salen solo entre la hora de inicio y fin (08:00-21:00 por defecto).
"""
from __future__ import annotations

import html as _html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

from sqlalchemy import text

from .db import engine, fila, filas, valor

WA, TG = 12, 20  # proveedor en smsmensajes (3 = SMS del Gateway Genérico)
TOPE_PRUEBA = 15  # modo prueba: como máximo 15 avisos al día al celular/correo de prueba

# clave, nombre, grupo, campo de la ficha, plantilla SMS/WhatsApp, plantilla Telegram, correo (None = no tiene),
# por defecto (sms, wa, correo, telegram), listo (ya se envía solo)
TIPOS = [
    ("factura", "Nueva factura", "Facturación y cobranza", "tipoaviso", "smsfactura", "tlfactura", "factura", (0, 1, 1, 1), True),
    ("recordatorio1", "Recordatorio de pago #1", "Facturación y cobranza", "tiporecordatorio", "smsnotificacion", "tlnotificacion", "avisosms", (1, 0, 1, 1), True),
    ("recordatorio2", "Recordatorio de pago #2", "Facturación y cobranza", "tiporecordatorio", "smsnotificacion2", "tlnotificacion", "avisosms2", (1, 0, 1, 1), True),
    ("recordatorio3", "Recordatorio de pago #3", "Facturación y cobranza", "tiporecordatorio", "smsnotificacion3", "tlnotificacion", "avisosms3", (1, 0, 1, 1), True),
    ("suspendido", "Servicio suspendido", "Facturación y cobranza", "tiporecordatorio", "smscorte", "smscorte", "avisocorte", (1, 1, 0, 1), True),
    ("reconexion", "Servicio reconectado", "Facturación y cobranza", "tiporecordatorio", "smsreconexion", "smsreconexion", "reconexion", (1, 0, 0, 1), True),
    ("pago", "Confirmación de pago", "Facturación y cobranza", "tiporecordatorio", "smsconfirmapago", "smsconfirmapago", "pago", (0, 1, 1, 1), True),
    ("bienvenida", "Bienvenida", "Atención al cliente", "tipoaviso", "smsbienvenida", "smsbienvenida", "newuser", (0, 1, 1, 1), True),
]
POR_CLAVE = {t[0]: t for t in TIPOS}
# datos que se pueden mandar como variables {{1}}, {{2}}… de una plantilla de WhatsApp aprobada por Meta
VARS_WA = [("nombre_cliente", "Nombre del cliente"), ("cedula_cliente", "DNI / RUC"), ("id_cliente", "Nº de cliente"),
           ("total", "Monto de la factura"), ("deuda", "Deuda total"), ("vencimiento", "Vencimiento"), ("corte", "Fecha de corte"),
           ("emitido", "Fecha de emisión"), ("nfactura", "Nº de factura"), ("plan", "Plan"), ("precio_plan", "Precio del plan"),
           ("fecha_instalacion", "Fecha de instalación"), ("url_portal", "Portal del cliente")]
# textos por defecto de plantillas que MikroWISP no tenía (se crean una vez; se editan en Ajustes › Editor plantillas)
PLANTILLAS_NUEVAS = {
    "smsreconexion": ("SMS servicio reconectado", "Estimado(a) {nombre_cliente}, su servicio de internet fue reactivado. "
                      "Gracias por su pago. Consultas: 080080383. INVENTA, la fibra que tu hogar merece."),
    # correo «servicio reconectado» (versión MikroWISP sencilla; por defecto se usa el diseño moderno)
    "reconexion": ("Tu servicio de internet fue reactivado", "<p>Hola {nombre_cliente},</p><p>Recibimos tu pago y tu servicio de internet "
                   "ya fue reactivado. Si aún no navegas, reinicia tu equipo (desconéctalo 30 segundos).</p>"
                   "<p>Consultas: 0800 80 383.<br>INVENTA, la fibra que tu hogar merece.</p>"),
}


# plantillas de Meta que trae cargadas Inventa ISP (Julio 20/12: estilo de los ejemplos de CNET con datos de INVENTA;
# textos en /mnt/project-files/mensajeria-maquetas/plantillas_whatsapp_meta.md). Solo se insertan si el aviso no tiene una.
WA_DEFECTO = {
    "bienvenida": ("bienvenida_inventa", "nombre_cliente,cedula_cliente,fecha_instalacion,precio_plan"),
    "factura": ("recibo_emitido_inventa", "nombre_cliente,total,vencimiento,cedula_cliente"),
    "recordatorio1": ("recordatorio_pago_inventa", "nombre_cliente,total,vencimiento,cedula_cliente"),
    "recordatorio2": ("riesgo_corte_inventa", "nombre_cliente,deuda"),
    "suspendido": ("servicio_suspendido_inventa", "nombre_cliente,deuda"),
    "reconexion": ("servicio_reconectado_inventa", "nombre_cliente"),
    "pago": ("pago_recibido_inventa", "nombre_cliente,total,nfactura"),
    "recordatorio3": ("recordatorio_final_inventa", "nombre_cliente,deuda"),
}
# plantillas creadas el 23/12 para avisos que ya tenían la marca msg_defectos_v1 (Julio en inventaBOT: «estén o no activos»).
# Solo se llena el nombre si sigue vacío; no cambia canales ni enciende nada.
WA_DEFECTO_V2 = {"recordatorio3": ("recordatorio_final_inventa", "nombre_cliente,deuda"),
                 "router_caido": ("router_caido_inventa", "nombre_nodo,fecha"),
                 "router_conectado": ("router_conectado_inventa", "nombre_nodo,fecha")}
# flujo de Julio (20/12): #1 un día antes del vencimiento, #2 un día antes del corte, #3 no se envía (solo si nunca se configuró)
REC_DEFECTO = {"notif_rec1": "v:-1", "notif_rec2": "c:1", "notif_rec3": "off"}


# ---------------------------------------------------------------- tablas y ajustes
_LISTO = [False]


def tablas():
    if _LISTO[0]:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_msg_reglas (tipo VARCHAR(30) PRIMARY KEY, sms TINYINT NOT NULL DEFAULT 0, "
                       "wa TINYINT NOT NULL DEFAULT 0, correo TINYINT NOT NULL DEFAULT 0, telegram TINYINT NOT NULL DEFAULT 0, "
                       "por INT NOT NULL DEFAULT 0, fecha DATETIME NULL)"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_msg_envios (id INT AUTO_INCREMENT PRIMARY KEY, fecha DATETIME NOT NULL, "
                       "tipo VARCHAR(30) NOT NULL, cliente INT NOT NULL, ref VARCHAR(40) NOT NULL DEFAULT '', canal VARCHAR(10) NOT NULL, "
                       "cola_id INT NOT NULL DEFAULT 0, UNIQUE KEY u (tipo, cliente, ref, canal), KEY f (fecha))"))
        # tanda: envío único lanzado a mano (p. ej. «Nueva factura» de los recibos de un día); 0 = aviso automático
        if not c.execute(text("SELECT COUNT(*) FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='iw_msg_envios' "
                              "AND column_name='tanda'")).scalar():
            c.execute(text("ALTER TABLE iw_msg_envios ADD COLUMN tanda INT NOT NULL DEFAULT 0, ADD KEY t (tanda), ADD KEY q (cola_id)"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_msg_tandas (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(150) NOT NULL, "
                       "tipo VARCHAR(30) NOT NULL, creado DATETIME NOT NULL, por INT NOT NULL DEFAULT 0, total INT NOT NULL DEFAULT 0)"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_msg_wa_estado (cola_id INT PRIMARY KEY, conv INT NOT NULL DEFAULT 0, "
                       "msg INT NOT NULL DEFAULT 0, estado VARCHAR(12) NOT NULL DEFAULT 'sent', error VARCHAR(300) NOT NULL DEFAULT '', "
                       "enviado DATETIME NULL, actualizado DATETIME NULL, KEY e (estado, enviado))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_msg_wa_plantillas (tipo VARCHAR(30) PRIMARY KEY, nombre VARCHAR(120) NOT NULL DEFAULT '', "
                       "idioma VARCHAR(10) NOT NULL DEFAULT 'es', categoria VARCHAR(20) NOT NULL DEFAULT 'UTILITY', "
                       "variables VARCHAR(500) NOT NULL DEFAULT '', boton VARCHAR(200) NOT NULL DEFAULT '', por INT NOT NULL DEFAULT 0, "
                       "fecha DATETIME NULL)"))
        # una sola vez (marca msg_defectos_v1): llena lo que siga vacío o «según ficha»; después manda lo que se guarde en pantalla
        if not c.execute(text("SELECT COUNT(*) FROM iw_ajustes WHERE clave='msg_defectos_v1'")).scalar():
            for tipo, (nombre, var) in WA_DEFECTO.items():
                c.execute(text("INSERT INTO iw_msg_wa_plantillas (tipo, nombre, idioma, categoria, variables, boton, fecha) "
                               "VALUES (:t, :n, 'es', 'UTILITY', :v, '', NOW()) ON DUPLICATE KEY UPDATE "
                               "variables=IF(nombre='', :v, variables), nombre=IF(nombre='', :n, nombre)"), {"t": tipo, "n": nombre, "v": var})
            for k, v in REC_DEFECTO.items():
                c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES (:k, :v) ON DUPLICATE KEY UPDATE "
                               "valor=IF(valor IN ('', 'ficha'), :v, valor)"), {"k": k, "v": v})
            c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES ('msg_defectos_v1', NOW())"))
        if not c.execute(text("SELECT COUNT(*) FROM iw_ajustes WHERE clave='msg_defectos_v2'")).scalar():
            for tipo, (nombre, var) in WA_DEFECTO_V2.items():
                c.execute(text("INSERT INTO iw_msg_wa_plantillas (tipo, nombre, idioma, categoria, variables, boton, fecha) "
                               "VALUES (:t, :n, 'es', 'UTILITY', :v, '', NOW()) ON DUPLICATE KEY UPDATE "
                               "variables=IF(nombre='', :v, variables), nombre=IF(nombre='', :n, nombre)"), {"t": tipo, "n": nombre, "v": var})
            c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES ('msg_defectos_v2', NOW())"))
        for k, (desc, txt) in PLANTILLAS_NUEVAS.items():
            if not c.execute(text("SELECT COUNT(*) FROM formatos WHERE tipoaviso=:t"), {"t": k}).scalar():
                c.execute(text("INSERT INTO formatos (html, tipoaviso, asuntofactura, tamano, ancho, alto, posicion, descripcion) "
                               "VALUES (:h, :t, :a, '', 0, 0, '', :d)"), {"h": txt, "t": k, "d": desc,
                                                                           "a": desc if not k.startswith("sms") else ""})
        # una sola vez (Julio 28/12): pie de los correos de router/emisor, que decía «Mikrowisp Manager»
        if not c.execute(text("SELECT COUNT(*) FROM iw_ajustes WHERE clave='pie_correos_inventaisp'")).scalar():
            c.execute(text("UPDATE formatos SET html=REPLACE(html, 'Mikrowisp Manager', 'Inventa ISP') "
                           "WHERE tipoaviso<>'contrato' AND html LIKE '%Mikrowisp Manager%'"))
            c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES ('pie_correos_inventaisp', NOW())"))
    _LISTO[0] = True


def ajuste(clave: str, defecto: str = "") -> str:
    return valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c=clave) or defecto


def guardar_ajuste(clave: str, v: str):
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES (:k, :v) ON DUPLICATE KEY UPDATE valor=:v"), {"k": clave, "v": v})


def activo() -> bool:
    return ajuste("notif_auto") == "on"


def reglas() -> dict:
    tablas()
    guardadas = {x["tipo"]: x for x in filas("SELECT * FROM iw_msg_reglas")}
    out = {}
    for t in TIPOS:
        g = guardadas.get(t[0])
        s, w, co, tg = (int(g["sms"]), int(g["wa"]), int(g["correo"]), int(g["telegram"])) if g else t[7]
        out[t[0]] = {"sms": s, "wa": w, "correo": co if t[6] else 0, "telegram": tg}
    return out


def horario() -> tuple[str, str]:
    return ajuste("notif_hora_desde", "08:00"), ajuste("notif_hora_hasta", "21:00")


def en_horario(ahora: datetime | None = None) -> bool:
    d, h = horario()
    hm = (ahora or datetime.now()).strftime("%H:%M")
    return d <= hm < h


def _lat1(s: str) -> str:
    """smsmensajes es latin1: lo que no cabe (emojis) se cambia."""
    s = (s or "").translate({0x2192: "->", 0x2013: "-", 0x2014: "-", 0x2026: "...", 0x201c: '"', 0x201d: '"', 0x2018: "'", 0x2019: "'"})
    return s.encode("latin-1", "replace").decode("latin-1")


def _texto(h: str) -> str:
    """Plantilla SMS guardada con HTML (o escapada) → texto plano."""
    from .plantillas import limpiar
    t = limpiar(h or "")
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    return _html.unescape(t).strip()


# ---------------------------------------------------------------- datos para las plantillas
def _ultima_impaga(cid: int) -> int:
    return int(valor("SELECT id FROM facturas WHERE idcliente=:c AND tipo=2 AND estado='No pagado' AND total>0 ORDER BY vencimiento DESC, id DESC LIMIT 1",
                     c=cid) or 0)


def _datos(cid: int, fid: int) -> dict:
    d = _datos_base(cid, fid)
    try:
        d.update(_datos_servicio(cid))
    except Exception:  # noqa: BLE001
        pass
    if "deuda" not in d:
        deuda = valor("SELECT COALESCE(SUM(total),0) FROM facturas WHERE idcliente=:c AND estado='No pagado'", c=cid) or 0
        d["deuda"] = f"S/. {float(deuda):,.2f}"
    return d


def _datos_servicio(cid: int) -> dict:
    """Datos extra para las plantillas de WhatsApp (bienvenida: plan, precio, fecha de instalación)."""
    s = fila("SELECT p.plan, s.costo, s.instalado FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil "
             "WHERE s.idcliente=:c ORDER BY s.id LIMIT 1", c=cid) or {}
    inst = s.get("instalado")
    return {"plan": s.get("plan") or "", "precio_plan": f"S/. {float(s.get('costo') or 0):,.2f}",
            "fecha_instalacion": inst.strftime("%d/%m/%Y") if hasattr(inst, "strftime") else ""}


def _datos_base(cid: int, fid: int) -> dict:
    if fid:
        from .plantillas import datos_factura
        try:
            d = datos_factura(fid)
            d["nombre_cliente"] = _html.unescape(d.get("nombre_cliente") or "")
            deuda = valor("SELECT COALESCE(SUM(total),0) FROM facturas WHERE idcliente=:c AND estado='No pagado'", c=cid) or 0
            d["deuda"] = f"S/. {float(deuda):,.2f}"
            return d
        except Exception:  # noqa: BLE001
            pass
    u = fila("SELECT id, nombre, cedula, movil, telefono, correo, direccion_principal FROM usuarios WHERE id=:i", i=cid) or {}
    return {"nombre_cliente": u.get("nombre") or "", "id_cliente": cid, "codigo_cliente": cid, "cedula_cliente": u.get("cedula") or "",
            "movil_cliente": u.get("movil") or "", "telefono_cliente": u.get("telefono") or "",
            "direccion_principal_cliente": u.get("direccion_principal") or "", "total": "", "corte": "", "vencimiento": ""}


def _plantilla(tipo_formato: str) -> dict | None:
    from .plantillas import formato
    return formato(tipo_formato)


def _render(h: str, d: dict) -> str:
    from .plantillas import render
    return render(h or "", d)


# ---------------------------------------------------------------- encolar
def _anotar(c, tipo: str, cid: int, ref: str, canal: str, tanda: int = 0) -> bool:
    """True si este aviso aún no se había mandado por este canal."""
    return bool(c.execute(text("INSERT IGNORE INTO iw_msg_envios (fecha, tipo, cliente, ref, canal, tanda) VALUES (NOW(), :t, :c, :r, :k, :n)"),
                          {"t": tipo, "c": cid, "r": ref[:40], "k": canal, "n": int(tanda or 0)}).rowcount)


COBRO = ("factura", "recordatorio1", "recordatorio2", "recordatorio3", "suspendido")


def sin_saldo(tipo: str, cid: int, fid: int) -> bool:
    """True si un aviso de cobro no tiene nada que cobrar: el recibo es de S/ 0 (o no hay recibo impago) y,
    para el aviso de suspensión, el cliente no debe nada."""
    if tipo == "suspendido":
        return float(valor("SELECT COALESCE(SUM(total),0) FROM facturas WHERE idcliente=:c AND tipo=2 AND estado='No pagado'", c=cid) or 0) <= 0
    if not fid:
        return True
    return float(valor("SELECT total FROM facturas WHERE id=:i", i=int(fid)) or 0) <= 0


def ya_pagado(cola_id: int, canal: str) -> str:
    """Motivo para no mandar un aviso de cobro que espera en la cola si su recibo ya se pagó ('' = se manda)."""
    canales = ("correo",) if canal == "correo" else ("sms", "wa", "telegram")
    x = fila("SELECT tipo, ref FROM iw_msg_envios WHERE cola_id=:q AND canal IN :k AND tipo IN :t LIMIT 1".replace(
        ":k", "(" + ",".join(f"'{k}'" for k in canales) + ")").replace(":t", "(" + ",".join(f"'{t}'" for t in COBRO) + ")"), q=int(cola_id))
    if not x or not str(x["ref"]).isdigit():
        return ""
    est = (valor("SELECT estado FROM facturas WHERE id=:i", i=int(x["ref"])) or "").lower()
    return f"No se envió: el recibo N° {int(x['ref'])} ya fue pagado" if est in ("pagado", "anulado") else ""


def _cola_movil(c, cid: int, numero: str, mensaje: str, proveedor: int, tipo: str, archivo: str = "", prueba: bool = False) -> int:
    """Deja el aviso en la cola. Una prueba va marcada «prueba» y sale a cualquier hora (w=0)."""
    return c.execute(text("INSERT INTO smsmensajes (user, enviado, ndestino, stado, mensaje, proveedor, error, adjunto, creado, w, archivo) "
                          "VALUES (:u, NOW(), :n, 'pendiente', :m, :p, '', :a, NOW(), :w, :f)"),
                     {"u": cid, "n": numero, "m": _lat1(mensaje)[:1000], "p": proveedor, "a": "prueba" if prueba else f"auto:{tipo}",
                      "f": archivo, "w": 0 if prueba else 1}).lastrowid


def wa_plantillas() -> dict:
    tablas()
    return {x["tipo"]: x for x in filas("SELECT * FROM iw_msg_wa_plantillas")}


# ---------------------------------------------------------------- botón web al final del mensaje (Julio 23/12)
URL_PAGOS, URL_WEB = "https://inventa.pe/formas-de-pago/", "https://www.inventa.pe"
BOTON_DEFECTO = {"factura": ("Ver formas de pago", URL_PAGOS), "recordatorio1": ("Ver formas de pago", URL_PAGOS),
                 "recordatorio2": ("Ver formas de pago", URL_PAGOS), "recordatorio3": ("Ver formas de pago", URL_PAGOS),
                 "suspendido": ("Ver formas de pago", URL_PAGOS), "reconexion": ("Visitar inventa.pe", URL_WEB),
                 "pago": ("Visitar inventa.pe", URL_WEB), "bienvenida": ("Visitar inventa.pe", URL_WEB)}
# correo moderno (diseno.CORREOS) -> aviso
AVISO_DE_CORREO = {"factura": "factura", "pago": "pago", "aviso1": "recordatorio1", "aviso2": "recordatorio2", "aviso3": "recordatorio3",
                   "corte": "suspendido", "bienvenida": "bienvenida", "reconexion": "reconexion"}


def boton_web(tipo: str) -> dict:
    """{"texto", "url", "sms"} del botón web de ese aviso (Configuración de mensajes › Botón web). url vacía = sin botón."""
    tx, url = BOTON_DEFECTO.get(tipo, ("", ""))
    out = {"texto": tx, "url": url, "sms": True}
    raw = ajuste("btn_web:" + tipo) if tipo in BOTON_DEFECTO else ""
    if raw:
        try:
            j = json.loads(raw)
            out.update(texto=str(j.get("texto") or "")[:25], url=str(j.get("url") or ""), sms=bool(j.get("sms", True)))
        except ValueError:
            pass
    return out


_GSM = set("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
_GSM_EXT = set("^{}\\[~]|€")


def sms_partes(msj: str) -> tuple[int, int]:
    """(caracteres que cuenta el SMS, tope de un solo mensaje): 160 con el alfabeto GSM, 70 si lleva tildes como á, í, ó, ú."""
    if all(ch in _GSM or ch in _GSM_EXT for ch in msj):
        return sum(2 if ch in _GSM_EXT else 1 for ch in msj), 160
    return len(msj), 70


def enlace_corto(url: str) -> str:
    u = re.sub(r"^https?://", "", (url or "").strip())
    return re.sub(r"^www\.", "", u).rstrip("/")


def sms_con_enlace(msj: str, tipo: str) -> tuple[str, bool]:
    """Agrega el enlace del botón web al final del SMS solo si sigue cabiendo en un mensaje (no lo parte). (texto, se agregó)."""
    b = boton_web(tipo)
    if not (b["url"] and b["sms"]) or not msj:
        return msj, False
    corto = enlace_corto(b["url"])
    if corto.lower() in msj.lower():
        return msj, False
    cand = msj.rstrip() + "\n" + corto
    n, tope = sms_partes(cand)
    if n <= tope:
        return cand, True
    return msj, False


# ---------------------------------------------------------------- plantillas de Meta que tiene Chatwoot (solo lectura)
def _comp(t: dict, tipo: str) -> dict:
    for x in t.get("components") or []:
        if (x.get("type") or "").upper() == tipo:
            return x
    return {}


def _meta_fila(t: dict) -> dict:
    cuerpo = _comp(t, "BODY").get("text") or ""
    cab = _comp(t, "HEADER")
    botones = [{"tipo": (b.get("type") or "").upper(), "texto": b.get("text") or "", "url": b.get("url") or "", "tel": b.get("phone_number") or ""}
               for b in _comp(t, "BUTTONS").get("buttons") or []]
    est = (t.get("status") or "").upper()
    return {"nombre": t.get("name") or "", "estado": est, "estado_txt": {"APPROVED": "Aprobada", "PENDING": "En revisión", "IN_APPEAL": "En apelación",
            "REJECTED": "Rechazada", "PAUSED": "Pausada", "DISABLED": "Desactivada"}.get(est, est.title() or "—"),
            "idioma": t.get("language") or "es", "categoria": (t.get("category") or "UTILITY").upper(),
            "encabezado": cab.get("text") or "" if (cab.get("format") or "TEXT").upper() == "TEXT" else "",
            "cuerpo": cuerpo, "pie": _comp(t, "FOOTER").get("text") or "", "botones": botones,
            "nvars": len(set(re.findall(r"\{\{(\d+)\}\}", cuerpo)))}


def wa_meta(refrescar: bool = False) -> tuple[list, str]:
    """Plantillas de Meta de la bandeja de WhatsApp tal como las tiene Chatwoot (GET /inboxes/{id}; nunca escribe nada).
    Se guardan 10 minutos en iw_ajustes «wa_meta_cache». Devuelve (lista, aviso de error o '')."""
    try:
        cache = json.loads(ajuste("wa_meta_cache") or "{}")
    except ValueError:
        cache = {}
    if not refrescar and cache.get("lista") is not None and time.time() - float(cache.get("t") or 0) < 600:
        return cache["lista"], cache.get("error") or ""
    c = conf(WA_CLAVES)
    lista, error = cache.get("lista") or [], ""
    if not (c["wa_url"] and c["wa_token"] and c["wa_inbox"]):
        error = "Falta configurar Chatwoot (URL, token y bandeja) en Ajustes › Servidores SMS › Configuración WTP"
    else:
        try:
            cod, j = _cw(c, "GET", f"/inboxes/{int(c['wa_inbox'])}")
            if cod == 200 and isinstance(j, dict):
                lista = sorted((_meta_fila(t) for t in (j.get("message_templates") or []) if isinstance(t, dict) and t.get("name")),
                               key=lambda x: x["nombre"])
                if not lista:
                    error = "Chatwoot no devolvió plantillas para esta bandeja"
            else:
                error = f"Chatwoot respondió HTTP {cod}"
        except Exception as e:  # noqa: BLE001
            error = f"Sin conexión con Chatwoot: {type(e).__name__}"
    t_ok = time.time() if not error else float(cache.get("t_ok") or 0)
    if error and lista:
        error += (f" · se muestra la copia del {datetime.fromtimestamp(t_ok).strftime('%d/%m/%Y %H:%M')}" if t_ok
                  else " · se muestra la última copia guardada")
    guardar_ajuste("wa_meta_cache", json.dumps({"t": time.time(), "t_ok": t_ok, "lista": lista, "error": error}, ensure_ascii=False))
    return lista, error


def wa_meta_dict() -> dict:
    try:
        return {x["nombre"]: x for x in json.loads(ajuste("wa_meta_cache") or "{}").get("lista") or []}
    except ValueError:
        return {}


def wa_tpl_espera(archivo: str | dict) -> str:
    """Motivo para no mandar todavía un WhatsApp cuya plantilla de Meta no está aprobada según Chatwoot ('' = se puede mandar).
    Si la plantilla no figura en la copia de Chatwoot no se frena (Meta decide al enviarla)."""
    if isinstance(archivo, str):
        try:
            archivo = json.loads(archivo) if archivo.strip().startswith("{") else {}
        except ValueError:
            archivo = {}
    nombre = (archivo or {}).get("tpl") or ""
    if not nombre:
        return ""
    wa_meta()  # copia de Chatwoot de hace 10 minutos como mucho
    t = wa_meta_dict().get(nombre)
    if t and t["estado"] != "APPROVED":
        return f"{ESPERA_META}: la plantilla «{nombre}» está «{t['estado_txt']}»"
    return ""


def boton_meta_fijo(nombre: str) -> bool | None:
    """True si la plantilla de Meta tiene botón con enlace fijo (no se manda parámetro), False si su enlace lleva {{1}},
    None si no se sabe (no está en la copia de Chatwoot o no tiene botón URL)."""
    t = wa_meta_dict().get(nombre)
    urls = [b["url"] for b in (t or {}).get("botones", []) if b["tipo"] == "URL"]
    if not urls:
        return None
    return not any("{{" in u for u in urls)


def params_wa(tipo: str, d: dict, pl: dict | None = None) -> dict | None:
    """Plantilla de Meta para este aviso con sus variables ya llenas, o None si el aviso va como texto libre."""
    pl = pl if pl is not None else wa_plantillas().get(tipo)
    if not pl or not (pl.get("nombre") or "").strip():
        return None
    body = {}
    for i, k in enumerate([x.strip() for x in (pl.get("variables") or "").split(",") if x.strip()], 1):
        v = _html.unescape(str(d.get(k) if d.get(k) not in (None, "") else "-"))
        body[str(i)] = " ".join(v.split())[:300]  # Meta no acepta saltos de línea ni tabulaciones en las variables
    out = {"tpl": pl["nombre"].strip(), "idioma": pl.get("idioma") or "es", "categoria": pl.get("categoria") or "UTILITY", "body": body}
    b = (pl.get("boton") or "").strip()
    if b:
        if b in dict(VARS_WA):  # compatibilidad: antes se elegía un dato de la lista
            b = "{" + b + "}"
        out["boton"] = re.sub(r"\{(\w+)\}", lambda m: _html.unescape(str(d.get(m.group(1)) or "")) if m.group(1) in dict(VARS_WA) else m.group(0), b)
        if boton_meta_fijo(out["tpl"]):  # el enlace del botón es fijo en Meta: mandar un parámetro haría fallar el envío
            out.pop("boton")
    return out


def _cola_correo(c, cid: int, destino: str, asunto: str, cuerpo: str, adjunto: str, fid: int) -> int:
    remitente = valor("SELECT value FROM tblconfiguration WHERE setting='correo_factura'") or ""
    return c.execute(text("INSERT INTO mail (userid, asunto, cuerpo, adjunto, enviado, estado, mailremitente, maildestino, log, pdfpayu, facturaid) "
                          "VALUES (:u, :a, :b, :adj, NOW(), 'pendiente', :r, :d, 'En cola', '', :f)"),
                     {"u": cid, "a": asunto[:250], "b": cuerpo, "adj": adjunto, "r": remitente, "d": destino, "f": fid}).lastrowid


CAMPOS_FICHA = {"tipoaviso": "Aviso nueva factura", "tiporecordatorio": "Recordatorios de pago"}
# Julio 23/12: la confirmación de pago se guía por «Aviso nueva factura», como en MikroWISP (se puede cambiar por aviso)
CAMPO_DEFECTO = {"pago": "tipoaviso"}


def campo_de(tipo: str) -> str:
    """Qué campo de la ficha decide los canales de este aviso (elegible en Configuración de mensajes)."""
    v = ajuste(f"notif_campo_{tipo}")
    return v if v in CAMPOS_FICHA else CAMPO_DEFECTO.get(tipo, POR_CLAVE[tipo][3])


def canales_para(tipo: str, cli: dict, regla: dict | None = None) -> list[str]:
    """Canales por los que sale `tipo` a este cliente: lo elegido en su ficha cruzado con la regla."""
    from .ciclo import MEDIOS
    t = POR_CLAVE[tipo]
    r = regla or reglas()[tipo]
    campo = campo_de(tipo)
    v = int(cli.get(campo) or 0)
    if campo == "tipoaviso" and ajuste("aviso_factura_ambos") == "on" and tipo == "factura":
        v = {0: 3, 1: 3, 2: 3, 4: 5, 6: 6}.get(v, v)  # Ajustes › Facturación automática: aviso de factura siempre por correo y SMS
    medios = MEDIOS.get(v, ())
    out = []
    if "sms" in medios:
        if r["sms"]:
            out.append("sms")
        if r["wa"]:
            out.append("wa")
    if "correo" in medios and r["correo"]:
        out.append("correo")
    if "telegram" in medios and r["telegram"]:
        out.append("telegram")
    return out


def notificar(tipo: str, cid: int, fid: int = 0, ref: str = "", forzar: bool = False, tanda: int = 0,
              prueba: dict | None = None) -> dict:
    """Encola el aviso `tipo` al cliente por los canales que tocan. Nunca lanza error (no frena pagos ni cortes).
    Con `prueba` ({"movil", "correo"}) arma el mismo aviso con los datos de este cliente pero lo manda solo a esos
    destinos, por los canales marcados en Configuración de mensajes, sin anotarlo al cliente ni esperar el horario.
    Devuelve {canal: id en cola | 'omitido' | 'sin dato'}."""
    try:
        if tipo not in POR_CLAVE or (not forzar and not activo()):
            return {}
        tablas()
        t = POR_CLAVE[tipo]
        cli = fila("SELECT u.id, u.nombre, u.movil, u.correo, u.estado, a.tipoaviso, a.tiporecordatorio, a.id_telegram "
                   "FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE u.id=:i", i=cid)
        if not cli:
            return {}
        if prueba is not None:
            r = reglas()[tipo]
            canales = [k for k in ("sms", "wa", "correo") if r[k]]
        else:
            canales = canales_para(tipo, cli)
        if not canales:
            return {}
        if not fid and tipo in ("recordatorio1", "recordatorio2", "recordatorio3", "suspendido"):
            fid = _ultima_impaga(cid)
        if tipo in COBRO and prueba is None and sin_saldo(tipo, cid, fid):
            return {"omitido": "recibo sin saldo por cobrar (S/ 0)"}  # no se cobra lo que no se debe
        ref = ref or (str(fid) if fid else datetime.now().strftime("%Y%m%d%H%M"))
        d = _datos(cid, fid)
        pm, pc = ajuste("notif_prueba_movil"), ajuste("notif_prueba_correo")
        if prueba is not None:
            pm, pc = "", ""
        elif (pm or pc) and int(valor("SELECT COUNT(*) FROM iw_msg_envios WHERE fecha >= CURDATE() AND cola_id>0") or 0) >= TOPE_PRUEBA:
            return {"prueba": "tope diario del modo prueba"}  # en modo prueba no se inunda el celular/correo de prueba
        movil = (pm or cli.get("movil") or "").strip()
        correo = (pc or (cli.get("correo") or "").split(",")[0]).strip()
        chat = str(int(cli.get("id_telegram") or 0) or "")
        if prueba is not None:  # nunca cae al celular o correo del cliente
            movil, correo, chat = (prueba.get("movil") or "").strip(), (prueba.get("correo") or "").strip(), ""
        res = {}
        with engine.begin() as c:
            for k in canales:
                dest = {"sms": movil, "wa": movil, "correo": correo if "@" in correo else "", "telegram": chat}[k]
                if not dest:
                    res[k] = "sin dato"
                    continue
                if prueba is None and not _anotar(c, tipo, cid, ref, k, tanda):
                    res[k] = "omitido"
                    continue
                if k in ("sms", "wa", "telegram"):
                    p = _plantilla(t[4] if k != "telegram" else t[5]) or _plantilla(t[4]) or {}
                    msj = _texto(_render(p.get("html") or "", d))
                    if k == "sms":
                        msj = sms_con_enlace(_lat1(msj), tipo)[0]
                    if not msj:
                        res[k] = "sin plantilla"
                        continue
                    tpl = params_wa(tipo, d) if k == "wa" else None
                    cola = _cola_movil(c, cid if prueba is None else 0, dest, msj, {"sms": 3, "wa": WA, "telegram": TG}[k], tipo,
                                       json.dumps(tpl, ensure_ascii=False) if tpl else "", prueba is not None)
                else:
                    from .diseno import CORREO_DE_MW, CORREOS, correo_html, es_moderno
                    ct = CORREO_DE_MW.get(t[6], t[6] if t[6] in CORREOS else "")
                    fx = fid or (int(valor("SELECT id FROM facturas WHERE idcliente=:c ORDER BY id DESC LIMIT 1", c=cid) or 0) if ct else 0)
                    if t[6] in ("factura", "pago") and fid:
                        asunto, cuerpo = correo_html(fid, t[6])
                        adj = t[6] if t[6] == "factura" else "recibo"
                    elif ct and fx and es_moderno(CORREOS[ct][0]):  # diseño moderno en uso (Ajustes › Editor plantillas)
                        asunto, cuerpo = correo_html(fx, ct)
                        adj = ""
                    else:
                        p = _plantilla(t[6]) or {}
                        if not p.get("html"):
                            res[k] = "sin plantilla"
                            continue
                        asunto, cuerpo, adj = _render(p.get("asuntofactura") or t[1], d), _render(p["html"], d), ""
                    cola = _cola_correo(c, cid if prueba is None else 0, dest, _html.unescape(asunto), cuerpo, adj, fid)
                if prueba is None:
                    c.execute(text("UPDATE iw_msg_envios SET cola_id=:q WHERE tipo=:t AND cliente=:c AND ref=:r AND canal=:k"),
                              {"q": cola, "t": tipo, "c": cid, "r": ref[:40], "k": k})
                res[k] = cola
        return res
    except Exception as e:  # noqa: BLE001
        try:
            from . import crud
            crud.log(cid, 0, f"Aviso automático «{tipo}» no se pudo encolar: {type(e).__name__}: {str(e)[:150]}")
        except Exception:  # noqa: BLE001
            pass
        return {"error": str(e)}


import threading as _th

_COLA: list = []
_CANDADO = _th.Lock()


def notificar_async(tipo: str, cid: int, fid: int = 0, ref: str = ""):
    """Para llamar desde una pantalla (o un lote de pagos BCP) sin hacer esperar: un solo hilo los procesa en orden."""
    if not activo():
        return
    import queue
    import threading
    with _CANDADO:
        if not _COLA:
            q: queue.Queue = queue.Queue()

            def _trabajar():
                while True:
                    a = q.get()
                    notificar(*a)
            threading.Thread(target=_trabajar, daemon=True, name="avisos-encolar").start()
            _COLA.append(q)
    _COLA[0].put((tipo, cid, fid, ref))


# ---------------------------------------------------------------- recordatorios del día
def regla_dias(i: int) -> tuple[str, int]:
    """Cuándo sale el recordatorio #i para todos (Julio 20/12): ('ficha', 0) = días de la ficha de cada cliente (como MikroWISP),
    ('v', n) = n días respecto al vencimiento (negativo = antes), ('c', n) = n días antes del corte, ('off', 0) = no se envía."""
    v = ajuste(f"notif_rec{i}", "ficha")
    if v in ("ficha", "off"):
        return v, 0
    try:
        modo, n = v.split(":")
        if modo in ("v", "c"):
            return modo, int(n)
    except ValueError:
        pass
    return "ficha", 0


def dia_recordatorio(i: int, vencimiento, a: dict, regla: tuple[str, int] | None = None):
    """Fecha en que toca el recordatorio #i de una factura que vence en `vencimiento` (a = fila de tblavisouser), o None."""
    modo, n = regla or regla_dias(i)
    if modo == "off":
        return None
    if modo == "v":
        return vencimiento + timedelta(days=n)
    if modo == "c":  # el corte llega el día siguiente a los días de gracia: 1 día antes del corte = último día de gracia
        return vencimiento + timedelta(days=int(a.get("corteautomatico") or 0) + 1 - n)
    try:
        dias = int(a.get(("avisosms", "avisosms2", "avisosms3")[i - 1]) or 0)
    except (TypeError, ValueError):
        dias = 0
    return vencimiento + timedelta(days=dias) if dias else None


def recordatorios_del_dia(hoy: date) -> int:
    """Un recordatorio por cada #1/#2/#3 que cae hoy en una factura impaga (los días: regla general o la ficha del cliente)."""
    n = 0
    reglas_ = {i: regla_dias(i) for i in (1, 2, 3)}
    clientes = {int(x["cliente"]): x for x in filas("SELECT cliente, avisosms, avisosms2, avisosms3, corteautomatico FROM tblavisouser")}
    for fx in filas("SELECT f.id, f.idcliente, f.vencimiento FROM facturas f JOIN usuarios u ON u.id=f.idcliente "
                    "WHERE f.tipo=2 AND f.estado='No pagado' AND f.total>0 AND u.estado<>'RETIRADO' AND f.vencimiento BETWEEN :d AND :h",
                    d=hoy - timedelta(days=30), h=hoy + timedelta(days=15)):
        a = clientes.get(int(fx["idcliente"]))
        if not a or not fx["vencimiento"] or str(fx["vencimiento"]).startswith("0000"):
            continue
        for i in (1, 2, 3):
            if dia_recordatorio(i, fx["vencimiento"], a, reglas_[i]) == hoy:
                res = notificar(f"recordatorio{i}", int(fx["idcliente"]), int(fx["id"]), ref=f"{fx['id']}")
                if any(isinstance(v, int) for v in res.values()):
                    n += 1
    return n


# ---------------------------------------------------------------- WhatsApp (Chatwoot · inventaBOT) y Telegram
WA_CLAVES = ["wa_url", "wa_token", "wa_cuenta", "wa_inbox", "wa_tipo", "wa_pausa", "wa_activo", "wa_costo", "wa_tope_dia"]
TG_CLAVES = ["tgc_token", "tgc_nombre", "tgc_pausa", "tgc_activo"]


def conf(claves: list[str]) -> dict:
    marcas = ", ".join(f":k{i}" for i in range(len(claves)))
    r = {x["clave"]: x["valor"] for x in filas(f"SELECT clave, valor FROM iw_ajustes WHERE clave IN ({marcas})",
                                                **{f"k{i}": k for i, k in enumerate(claves)})}
    return {k: r.get(k, "") or "" for k in claves}


def _cw(c: dict, metodo: str, ruta: str, datos: dict | None = None) -> tuple[int, dict | list | str]:
    url = c["wa_url"].rstrip("/") + f"/api/v1/accounts/{int(c['wa_cuenta'] or 1)}" + ruta
    cuerpo = json.dumps(datos).encode() if datos is not None else None
    # Authorization: Bearer (inventaBOT 23/12: «api_access_token» con guion bajo da 401 detrás del proxy de chatwoot.inventa.red)
    rq = urllib.request.Request(url, data=cuerpo, method=metodo, headers={"Authorization": "Bearer " + c["wa_token"].strip(),
                                                                          "Content-Type": "application/json", "User-Agent": "InventaISP"})
    try:
        with urllib.request.urlopen(rq, timeout=25) as r:
            raw, cod = r.read().decode("utf-8", "replace"), r.status
    except urllib.error.HTTPError as e:
        raw, cod = e.read()[:800].decode("utf-8", "replace"), e.code
    try:
        return cod, json.loads(raw)
    except ValueError:
        return cod, raw


def _e164(numero: str) -> str:
    from .sms import _numero
    d = _numero(numero)  # primer celular válido si la ficha tiene dos
    if len(d) == 9:
        d = "51" + d
    return "+" + d


def wa_bandejas(c: dict | None = None) -> tuple[bool, list | str]:
    """Bandejas (inboxes) de Chatwoot, para elegir la de WhatsApp."""
    c = c or conf(WA_CLAVES)
    if not (c["wa_url"] and c["wa_token"]):
        return False, "Falta la URL o el token de Chatwoot"
    try:
        cod, j = _cw(c, "GET", "/inboxes")
    except Exception as e:  # noqa: BLE001
        return False, f"Sin conexión con Chatwoot: {type(e).__name__}: {str(e)[:150]}"
    if cod != 200 or not isinstance(j, dict):
        return False, f"Chatwoot respondió HTTP {cod}: {str(j)[:200]}"
    return True, [{"id": x.get("id"), "nombre": x.get("name"), "canal": x.get("channel_type"), "numero": x.get("phone_number") or ""}
                  for x in j.get("payload", [])]


# Límites del número de cobranza (datos de inventaBOT, 23/12): Chatwoot admite 100 búsquedas de contacto por minuto
# en toda la cuenta (compartidas con los asesores) y Meta unos 2,000 clientes distintos cada 24 h (todos los números).
BUSQ_MIN = 40          # búsquedas por minuto que se permite Inventa ISP (cola + envío masivo)
WA_TOPE_DEFECTO = 1500  # números distintos por 24 h (Configuración WTP › Tope diario)
_BUSQ: list[float] = []
_BUSQ_LOCK = __import__("threading").Lock()


def _cupo_busqueda():
    """Espera lo necesario para no pasar de BUSQ_MIN búsquedas de contacto por minuto (todos los hilos)."""
    while True:
        with _BUSQ_LOCK:
            ahora = time.time()
            _BUSQ[:] = [t for t in _BUSQ if ahora - t < 60]
            if len(_BUSQ) < BUSQ_MIN:
                _BUSQ.append(ahora)
                return
            espera = 60 - (ahora - _BUSQ[0]) + 0.1
        time.sleep(min(max(espera, 0.5), 10))


def wa_tope_dia() -> int:
    v = "".join(ch for ch in (ajuste("wa_tope_dia") or "") if ch.isdigit())
    return int(v) if v else WA_TOPE_DEFECTO


def wa_numeros_24h() -> int:
    return int(valor("SELECT COUNT(DISTINCT ndestino) FROM smsmensajes WHERE proveedor=12 AND stado='enviado' "
                     "AND enviado >= NOW() - INTERVAL 24 HOUR") or 0)


def wa_permitido(numero: str, reserva: int = 0) -> bool:
    """False si mandar a este número pasaría el tope diario de números distintos (repetir a uno ya escrito hoy no suma).
    `reserva` deja cupo libre (el envío masivo deja sitio a los avisos de cobro pendientes)."""
    if valor("SELECT 1 FROM smsmensajes WHERE proveedor=12 AND stado='enviado' AND ndestino=:n "
             "AND enviado >= NOW() - INTERVAL 24 HOUR LIMIT 1", n=numero):
        return True
    return wa_numeros_24h() + reserva < wa_tope_dia()


def wa_auto_pendientes() -> int:
    """WhatsApp de avisos automáticos (cobro) esperando en la cola y que pueden salir ahora."""
    return int(valor("SELECT COUNT(*) FROM smsmensajes WHERE proveedor=12 AND stado='pendiente' AND adjunto LIKE 'auto:%' "
                     "AND creado >= NOW() - INTERVAL 48 HOUR AND (w<>1 OR :h=1) AND error NOT LIKE 'Esperando aprobación de Meta%'",
                     h=int(en_horario())) or 0)


def enviar_wa(numero: str, mensaje: str, nombre: str = "", plantilla: str | dict = "", cola_id: int = 0) -> tuple[bool, str]:
    """Manda un WhatsApp por Chatwoot: busca (o crea) el contacto y su conversación en la bandeja de WhatsApp y escribe.
    Con `plantilla` ({"tpl", "idioma", "categoria", "body", "boton"}) manda la plantilla aprobada por Meta (template_params),
    que es lo único que WhatsApp oficial deja enviar fuera de la ventana de 24 h."""
    if isinstance(plantilla, str):
        try:
            plantilla = json.loads(plantilla) if plantilla.strip().startswith("{") else {}
        except ValueError:
            plantilla = {}
    msj = {"content": mensaje, "message_type": "outgoing", "private": False}
    if plantilla and plantilla.get("tpl"):
        tp = {"name": plantilla["tpl"], "category": plantilla.get("categoria") or "UTILITY", "language": plantilla.get("idioma") or "es",
              "processed_params": {"body": plantilla.get("body") or {}}}
        if plantilla.get("boton"):
            tp["processed_params"]["buttons"] = [{"type": "url", "parameter": str(plantilla["boton"])}]
        msj["template_params"] = tp
    c = conf(WA_CLAVES)
    if not (c["wa_url"] and c["wa_token"] and c["wa_inbox"]):
        return False, "Falta configurar Chatwoot (URL, token y bandeja) en Ajustes › Servidores SMS › Configuración WTP"
    tel = _e164(numero)
    if len(tel) < 11:
        return False, f"Número no válido: {numero}"
    inbox = int(c["wa_inbox"])
    try:
        _cupo_busqueda()
        cod, j = _cw(c, "GET", "/contacts/search?" + urllib.parse.urlencode({"q": tel}))
        contacto = None
        if cod == 200 and isinstance(j, dict):
            for x in j.get("payload", []):
                if (x.get("phone_number") or "") == tel:
                    contacto = x
                    break
        if not contacto:
            cod, j = _cw(c, "POST", "/contacts", {"inbox_id": inbox, "name": nombre or tel, "phone_number": tel})
            if cod >= 300 or not isinstance(j, dict):
                return False, f"No se pudo crear el contacto en Chatwoot (HTTP {cod}): {str(j)[:200]}"
            contacto = (j.get("payload") or {}).get("contact") or j.get("payload") or {}
        cid = contacto.get("id")
        conv = None
        cod, j = _cw(c, "GET", f"/contacts/{cid}/conversations")
        if cod == 200 and isinstance(j, dict):
            for x in j.get("payload", []):
                if int(x.get("inbox_id") or 0) == inbox and x.get("status") != "resolved":
                    conv = x.get("id")
                    break
        if not conv and "template_params" in msj:  # la plantilla va como mensaje de una conversación nueva (sin texto libre)
            fuente = ""
            for ci in contacto.get("contact_inboxes") or []:
                if int((ci.get("inbox") or {}).get("id") or ci.get("inbox_id") or 0) == inbox:
                    fuente = ci.get("source_id") or ""
            datos = {"inbox_id": inbox, "contact_id": cid}
            if fuente:
                datos["source_id"] = fuente
            cod, j = _cw(c, "POST", "/conversations", datos)
            if cod >= 300 or not isinstance(j, dict) or not j.get("id"):
                return False, f"No se pudo abrir la conversación en Chatwoot (HTTP {cod}): {str(j)[:200]}"
            conv = j["id"]
        if conv:
            cod, j = _cw(c, "POST", f"/conversations/{conv}/messages", msj)
        else:
            fuente = ""
            for ci in contacto.get("contact_inboxes") or []:
                if int((ci.get("inbox") or {}).get("id") or ci.get("inbox_id") or 0) == inbox:
                    fuente = ci.get("source_id") or ""
            datos = {"inbox_id": inbox, "contact_id": cid, "message": {"content": mensaje}}
            if fuente:
                datos["source_id"] = fuente
            cod, j = _cw(c, "POST", "/conversations", datos)
    except Exception as e:  # noqa: BLE001
        return False, f"Sin conexión con Chatwoot: {type(e).__name__}: {str(e)[:150]}"
    ok = 200 <= cod < 300
    if ok and cola_id and isinstance(j, dict):
        # para seguir el estado real (entregado / leído / falló) que WhatsApp le informa a Chatwoot
        if j.get("conversation_id"):  # respuesta = el mensaje
            cv, mg = int(j.get("conversation_id") or 0), int(j.get("id") or 0)
        else:  # respuesta = la conversación nueva (el id del mensaje se busca después)
            cv, mg = int(j.get("id") or 0), 0
        try:
            with engine.begin() as cx:
                cx.execute(text("REPLACE INTO iw_msg_wa_estado (cola_id, conv, msg, estado, error, enviado, actualizado) "
                                "VALUES (:q, :c, :m, 'sent', '', NOW(), NOW())"), {"q": cola_id, "c": cv, "m": mg})
        except Exception:  # noqa: BLE001
            pass
    return ok, f"HTTP {cod}: {str(j)[:250]}"


ESTADOS_WA = {"sent": "ENVIADO", "delivered": "ENTREGADO", "read": "LEÍDO", "failed": "FALLÓ"}
# errores frecuentes de WhatsApp (Meta) explicados
ERRORES_WA = {"131026": "No se pudo entregar: el número no tiene WhatsApp o su app está desactualizada",
              "131047": "Fuera de la ventana de 24 h: hay que enviarlo con una plantilla aprobada",
              "131049": "Meta no lo entregó para cuidar la experiencia del cliente (demasiados mensajes de marketing)",
              "131050": "El cliente pidió no recibir mensajes de marketing",
              "131042": "Problema de pago en la cuenta de WhatsApp Business",
              "132000": "La cantidad de variables no coincide con la plantilla",
              "132001": "La plantilla no existe o no está aprobada en ese idioma",
              "132015": "La plantilla está pausada por baja calidad", "132016": "La plantilla está desactivada por baja calidad",
              "131056": "Demasiados mensajes seguidos al mismo número; reintentar más tarde"}


def _error_wa(err: str) -> str:
    cod = re.match(r"\D*(\d{6})", err or "")
    return f"{ERRORES_WA[cod.group(1)]} ({err})" if cod and cod.group(1) in ERRORES_WA else err


def estados_wa(maximo: int = 200) -> int:
    """Pregunta a Chatwoot el estado de los WhatsApp de las últimas 72 h que aún no están leídos ni fallidos."""
    c = conf(WA_CLAVES)
    if not (c["wa_url"] and c["wa_token"]):
        return 0
    pend = filas("SELECT e.cola_id, e.conv, e.msg, s.mensaje FROM iw_msg_wa_estado e JOIN smsmensajes s ON s.id=e.cola_id "
                 "WHERE e.estado IN ('sent', 'delivered') AND e.conv>0 AND e.enviado >= :d ORDER BY e.actualizado LIMIT :l",
                 d=datetime.now() - timedelta(hours=72), l=maximo)
    n = 0
    por_conv: dict = {}
    for x in pend:
        por_conv.setdefault(int(x["conv"]), []).append(x)
    for conv, lst in por_conv.items():
        try:
            cod, j = _cw(c, "GET", f"/conversations/{conv}/messages")
        except Exception:  # noqa: BLE001
            continue
        msgs = (j.get("payload") if isinstance(j, dict) else None) or []
        salientes = [m for m in msgs if int(m.get("message_type") or 0) == 1]
        for x in lst:
            m = next((m for m in msgs if int(m.get("id") or 0) == int(x["msg"])), None) if x["msg"] else None
            if not m and x["msg"]:  # la API trae solo los últimos 20: se pide la tanda que termina en ese mensaje
                try:
                    cod2, j2 = _cw(c, "GET", f"/conversations/{conv}/messages?before={int(x['msg']) + 1}")
                    m = next((m for m in ((j2.get("payload") if isinstance(j2, dict) else None) or [])
                              if int(m.get("id") or 0) == int(x["msg"])), None)
                except Exception:  # noqa: BLE001
                    m = None
            if not m and not x["msg"]:  # conversación nueva: su primer mensaje saliente
                m = salientes[0] if salientes else None
            if not m:
                continue
            est = str(m.get("status") or "sent")
            err = _error_wa(str(((m.get("content_attributes") or {}).get("external_error")) or ""))[:300]
            with engine.begin() as cx:
                cx.execute(text("UPDATE iw_msg_wa_estado SET msg=:m, estado=:e, error=:r, actualizado=NOW() WHERE cola_id=:q"),
                           {"m": int(m.get("id") or 0), "e": est if est in ESTADOS_WA else "sent", "r": err, "q": x["cola_id"]})
                if est == "failed":
                    cx.execute(text("UPDATE smsmensajes SET error=:r WHERE id=:q"), {"r": ("WhatsApp: " + (err or "no entregado"))[:500], "q": x["cola_id"]})
            n += 1
    return n


def enviar_tg(chat: str, mensaje: str) -> tuple[bool, str]:
    c = conf(TG_CLAVES)
    if not c["tgc_token"]:
        return False, "Falta el token del bot de Telegram (Ajustes › Servidores SMS › Telegram)"
    datos = urllib.parse.urlencode({"chat_id": chat, "text": mensaje}).encode()
    rq = urllib.request.Request(f"https://api.telegram.org/bot{c['tgc_token'].strip()}/sendMessage", data=datos)
    try:
        with urllib.request.urlopen(rq, timeout=20) as r:
            j = json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read().decode() or "{}")
        except ValueError:
            j = {"description": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001
        return False, f"Sin conexión con Telegram: {type(e).__name__}"
    return bool(j.get("ok")), "ok" if j.get("ok") else str(j.get("description") or j)[:250]


RECORDATORIOS_DEL_DIA = ("auto:recordatorio1", "auto:recordatorio2", "auto:recordatorio3")


def vencer_recordatorios() -> int:
    """Un recordatorio que no salió el día que tocaba no se manda atrasado al día siguiente."""
    with engine.begin() as c:
        return c.execute(text("UPDATE smsmensajes SET stado='cancelado', error='No salió el día que tocaba (recordatorio vencido)' "
                              "WHERE stado='pendiente' AND adjunto IN :a AND creado < CURDATE()").bindparams(
                                  __import__("sqlalchemy").bindparam("a", expanding=True)), {"a": list(RECORDATORIOS_DEL_DIA)}).rowcount


ESPERA_META = "Esperando aprobación de Meta"


def _liberar_aprobadas():
    """Los WhatsApp en espera no entran a la vuelta (así no tapan a los demás, sean cuantos sean). Cuando su plantilla
    ya figura aprobada en Chatwoot se les borra el motivo y vuelven a la cola; se revisa una vez por plantilla, no por mensaje."""
    for x in filas("SELECT DISTINCT error FROM smsmensajes WHERE stado='pendiente' AND proveedor=:p AND error LIKE :e "
                   "AND creado >= NOW() - INTERVAL 48 HOUR", p=WA, e=ESPERA_META + "%"):
        m = re.search(r"«([^»]+)»", x["error"] or "")
        if m and not wa_tpl_espera({"tpl": m.group(1)}):
            with engine.begin() as c:
                c.execute(text("UPDATE smsmensajes SET error='' WHERE stado='pendiente' AND proveedor=:p AND error=:e"),
                          {"p": WA, "e": x["error"]})


def _despachar(proveedor: int, enviar, pausa: int, maximo: int = 30) -> int:
    n = 0
    if proveedor == WA:
        pausa = max(1, pausa)  # pausa mínima de 1 s en WhatsApp
    if proveedor == WA:
        _liberar_aprobadas()
    for m in filas("SELECT s.id, s.ndestino, s.mensaje, s.w, s.archivo, s.adjunto, u.nombre FROM smsmensajes s LEFT JOIN usuarios u ON u.id=s.user "
                   "WHERE s.stado='pendiente' AND s.proveedor=:p AND s.creado >= :d AND (s.w<>1 OR :hor=1) "
                   "AND COALESCE(s.adjunto,'') NOT LIKE 'masivo:%' AND COALESCE(s.error,'') NOT LIKE :esp ORDER BY s.id LIMIT :l",
                   p=proveedor, d=datetime.now() - timedelta(hours=48), l=maximo * 10, hor=int(en_horario()), esp=ESPERA_META + "%"):
        if n >= maximo:
            break
        pagado = ya_pagado(int(m["id"]), "wa") if (m["adjunto"] or "").startswith("auto:") else ""
        if pagado:  # se pagó mientras esperaba en la cola
            with engine.begin() as c:
                c.execute(text("UPDATE smsmensajes SET stado='cancelado', error=:e WHERE id=:i"), {"e": pagado, "i": m["id"]})
            continue
        espera = wa_tpl_espera(m["archivo"] or "") if proveedor == WA else ""
        if espera:  # plantilla en revisión, pausada o rechazada: queda pendiente con el motivo (no falla ni sale por otro canal)
            with engine.begin() as c:
                c.execute(text("UPDATE smsmensajes SET error=:e WHERE id=:i AND error<>:e"), {"e": espera[:500], "i": m["id"]})
            continue
        if proveedor == WA and not wa_permitido(m["ndestino"]):
            with engine.begin() as c:  # queda pendiente: sale cuando se libere cupo (o vence a las 48 h)
                c.execute(text("UPDATE smsmensajes SET error=:e WHERE id=:i"),
                          {"e": f"Esperando cupo: tope diario de {wa_tope_dia()} números de WhatsApp alcanzado", "i": m["id"]})
            break
        ok, det = (enviar(m["ndestino"], m["mensaje"], m["nombre"] or "", m["archivo"] or "", int(m["id"])) if proveedor == WA
                   else enviar(m["ndestino"], m["mensaje"]))
        with engine.begin() as c:
            c.execute(text("UPDATE smsmensajes SET stado=:s, error=:e, enviado=NOW() WHERE id=:i"),
                      {"s": "enviado" if ok else "error", "e": "" if ok else det[:500], "i": m["id"]})
        n += 1
        if pausa:
            time.sleep(min(pausa, 10))
    return n


_ULT_ESTADO = [0.0]


def tick():
    """Cada ~30 s (hilo propio): colas de WhatsApp y Telegram y recordatorios del día."""
    tablas()
    try:
        vencer_recordatorios()
    except Exception:  # noqa: BLE001
        pass
    w = conf(WA_CLAVES)
    if w["wa_activo"] == "on":
        _despachar(WA, enviar_wa, int(w["wa_pausa"] or 0))
        if time.time() - _ULT_ESTADO[0] > 300:  # estado real de entrega cada 5 min
            _ULT_ESTADO[0] = time.time()
            try:
                estados_wa()
            except Exception:  # noqa: BLE001
                pass
    t = conf(TG_CLAVES)
    if t["tgc_activo"] == "on":
        _despachar(TG, enviar_tg, int(t["tgc_pausa"] or 0))
    if activo():
        hoy = datetime.now()
        if hoy.strftime("%H:%M") >= ajuste("notif_hora_recordatorios", "09:00") and ajuste("notif_recordatorios_dia") != hoy.date().isoformat():
            guardar_ajuste("notif_recordatorios_dia", hoy.date().isoformat())
            n = recordatorios_del_dia(hoy.date())
            from . import crud
            crud.log(0, 0, f"Recordatorios de pago del {hoy:%d/%m/%Y}: {n} cliente(s) avisado(s)")


def enviados(dias: int = 30) -> dict:
    """{tipo: {canal: cantidad}} de los últimos días (para la pantalla de configuración)."""
    tablas()
    out: dict = {}
    for x in filas("SELECT tipo, canal, COUNT(*) n FROM iw_msg_envios WHERE fecha >= :d GROUP BY tipo, canal",
                   d=datetime.now() - timedelta(days=dias)):
        out.setdefault(x["tipo"], {})[x["canal"]] = int(x["n"])
    return out


def _bucle():
    time.sleep(40)
    while True:
        try:
            tick()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(30)


def iniciar():
    import threading
    threading.Thread(target=_bucle, daemon=True, name="avisos-clientes").start()


# ---------------------------------------------------------------- alertas internas (al personal, no a clientes)
# Julio 21/12: elegir en Configuración de mensajes por dónde sale el aviso de router/nodo caído y de vuelta en línea.
# clave, nombre, plantilla SMS/WhatsApp, plantilla correo, por defecto (sms, wa, correo, telegram) = como salía antes
ALERTAS = [("router_caido", "Router / nodo caído", "sms_nodo_caido", "downnodo", (1, 0, 0, 1)),
           ("router_conectado", "Router / nodo conectado otra vez", "sms_nodo_conectado", "upnodo", (1, 0, 0, 1))]


def reglas_alertas() -> dict:
    tablas()
    g = {x["tipo"]: x for x in filas("SELECT * FROM iw_msg_reglas WHERE tipo LIKE 'router\\_%'")}
    return {t[0]: ({k: int(g[t[0]][k]) for k in ("sms", "wa", "correo", "telegram")} if t[0] in g
                   else dict(zip(("sms", "wa", "correo", "telegram"), t[4]))) for t in ALERTAS}


def partir(v: str) -> list[str]:
    return [x for x in re.split(r"[,;\s]+", v or "") if x]


def destinos_alertas() -> tuple[list[str], list[str]]:
    """Celulares y correos del personal (los mismos de Ajustes › General: Emisor/Router Caído)."""
    v = {x["setting"]: x["value"] for x in filas("SELECT setting, value FROM tblconfiguration WHERE setting IN ('sms_numero', 'correo_notificacion')")}
    return ([x for x in partir(v.get("sms_numero")) if x.lstrip("+").isdigit()], [x for x in partir(v.get("correo_notificacion")) if "@" in x])


def alerta_router(caido: bool, nodo: str, ip: str, prueba: bool = False) -> dict:
    """Pone en cola la alerta por SMS, WhatsApp y correo según Configuración de mensajes. Devuelve {canal: cantidad} y
    'telegram': si toca mandarla a los grupos (lo hace respaldo.py). Un canal con problemas no frena a los demás."""
    t = ALERTAS[0 if caido else 1]
    regla = reglas_alertas()[t[0]]
    ahora = datetime.now()
    d = {"nombre_nodo": nodo, "ip_nodo": ip, "fecha": f"{ahora:%d/%m/%Y %H:%M}"}
    pre = "PRUEBA - " if prueba else ""
    cel, cor = destinos_alertas()
    res = {"telegram": bool(regla["telegram"])}

    def anotar(c, canal):
        if not prueba:
            _anotar(c, t[0], 0, ahora.strftime("%Y%m%d%H%M%S ") + nodo, canal)

    if (regla["sms"] or regla["wa"]) and cel:
        msj = pre + (_texto(_render((_plantilla(t[2]) or {}).get("html") or "", d))
                     or f"Router {'desconectado' if caido else 'conectado'}: {nodo} ({ip}) {d['fecha']}")
        for canal, prov in (("sms", 3), ("wa", WA)):
            if not regla[canal]:
                continue
            try:
                tpl = None
                if canal == "wa":
                    pl = wa_plantillas().get(t[0])
                    tpl = params_wa(t[0], {"nombre_nodo": pre + nodo, "fecha": d["fecha"]}, {**pl, "variables": "nombre_nodo,fecha", "boton": ""}) if pl else None
                with engine.begin() as c:
                    for n in cel:
                        c.execute(text("INSERT INTO smsmensajes (user, enviado, ndestino, stado, mensaje, proveedor, error, adjunto, creado, w, archivo) "
                                       "VALUES (0, NOW(), :n, 'pendiente', :m, :p, '', :a, NOW(), 0, :f)"),  # w=0: a cualquier hora
                                  {"a": f"alerta:{t[0]}", "n": n, "m": _lat1(msj)[:1000], "p": prov, "f": json.dumps(tpl, ensure_ascii=False) if tpl else ""})
                    anotar(c, canal)
                res[canal] = len(cel)
            except Exception:  # noqa: BLE001
                res[canal] = 0
    if regla["correo"] and cor:
        try:
            from .diseno import correo_alerta_html
            mod = correo_alerta_html(caido, {"nombre": nodo, "ip": ip, "fecha": d["fecha"]})
            if mod:
                with engine.begin() as c:
                    for m in cor:
                        _cola_correo(c, 0, m, (pre + mod[0])[:50], mod[1], "", 0)
                    anotar(c, "correo")
                res["correo"] = len(cor)
                return res
            p = _plantilla(t[3]) or {}
            from .diseno import ajustes as _aj
            cuerpo = _render(p.get("html") or "", {**{k: _html.escape(str(v)) for k, v in d.items()}, "url_logo": _aj()["url_logo_correo"]})
            if not cuerpo.strip():
                cuerpo = f"<p>Router {'desconectado' if caido else 'conectado'}: <b>{_html.escape(nodo)}</b> ({_html.escape(ip)}) {d['fecha']}</p>"
            with engine.begin() as c:
                for m in cor:
                    _cola_correo(c, 0, m, (pre + ("Nodo caído: " if caido else "Nodo en línea: ") + nodo)[:50], cuerpo, "", 0)
                anotar(c, "correo")
            res["correo"] = len(cor)
        except Exception:  # noqa: BLE001
            res["correo"] = 0
    return res
