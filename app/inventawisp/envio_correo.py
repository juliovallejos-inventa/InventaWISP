"""Envío real de la cola de correos (tabla mail) por el servidor de Ajustes › Servidor de correo (Julio, 18/12).

Solo sale lo que entra a la cola DESPUÉS de encenderlo: al activarlo se anota el último Nº de correo y lo anterior
(pendientes viejos) no se envía. Al apagarlo, la marca se borra; al volver a encenderlo empieza otra vez desde ese momento.
Respeta el «Límite de envío» de Ajustes. Corre dentro del reloj de automatico (cada ~30 s).
"""
import html
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr

from sqlalchemy import text

from . import crud
from .db import engine, filas, valor

CLAVES = ["correo_envio_real", "correo_envio_desde", "correo_host", "correo_port", "correo_user", "correo_secure", "correo_aun", "correo_pass",
          "correo_autentificacion", "limite_mail", "valor_limite_mail", "correo_firma"]


def _conf():
    return crud.ajustes_leer(CLAVES)


def activo() -> bool:
    return (_conf().get("correo_envio_real") or "") == "si"


def _cupo(c) -> int:
    """Cuántos se pueden mandar ahora según el límite de Ajustes."""
    lim, n = c.get("limite_mail") or "libre", int(c.get("valor_limite_mail") or 0)
    if lim == "libre" or n <= 0:
        return 20
    ventana = {"dia": timedelta(days=1), "hora": timedelta(hours=1), "minuto": timedelta(minutes=1)}.get(lim, timedelta(days=1))
    hechos = int(valor("SELECT COUNT(*) FROM mail WHERE estado='enviado' AND enviado >= :d", d=datetime.now() - ventana) or 0)
    return max(0, min(20, n - hechos))


def _servidor(c):
    seg, host = c.get("correo_secure") or "ssl", c.get("correo_host") or ""
    puerto = int(c.get("correo_port") or (465 if seg == "ssl" else 587))
    ctx = ssl.create_default_context()
    if seg == "ssl":
        srv = smtplib.SMTP_SSL(host, puerto, timeout=25, context=ctx)
    else:
        srv = smtplib.SMTP(host, puerto, timeout=25)
        srv.ehlo()
        if seg == "tls":
            srv.starttls(context=ctx)
            srv.ehlo()
    if (c.get("correo_aun") or "true") == "true":
        srv.login(c.get("correo_user") or "", c.get("correo_pass") or "")
    return srv


def _mensaje(c, m) -> EmailMessage:
    cuerpo = m["cuerpo"] or ""
    if "&lt;" in cuerpo[:200]:  # MikroWISP guarda el HTML escapado
        cuerpo = html.unescape(cuerpo)
    usuario = c.get("correo_user") or ""
    msg = EmailMessage()
    asunto = (m["asunto"] or "Inventa").replace("\n", " ")[:250]
    if (m.get("adjunto") or "") == "factura":  # copias viejas decían «Recibo» también con el formato Factura
        asunto = asunto.replace("Recibo N°", "Factura N°")
    msg["Subject"] = asunto
    msg["From"] = formataddr(("Inventa Telecom", usuario))
    rem = (m["mailremitente"] or "").strip()
    if rem and rem.lower() != usuario.lower():
        msg["Reply-To"] = rem
    msg["To"] = m["maildestino"]
    # el Nº de correo viaja en el Message-ID: el aviso de rebote lo devuelve y así se sabe cuál rebotó
    msg["Message-ID"] = f"<iw-mail-{int(m['id'])}.{int(datetime.now().timestamp())}@{(usuario.split('@')[-1] or 'inventa.local')}>"
    if (m.get("cc") or "").strip():  # copia (CC), p. ej. proformas enviadas a varios
        msg["Cc"] = m["cc"]
    msg.set_content("Para ver este mensaje abre el correo en un programa que muestre HTML.")
    msg.add_alternative(cuerpo, subtype="html")
    for nombre, datos in _adjuntos(m):
        msg.add_attachment(datos, maintype="application", subtype="pdf", filename=nombre)
    return msg


def _marcar_viejos(tope: int):
    """Los pendientes de antes de encender el envío no salen: se marcan para que no queden como PENDIENTE para siempre."""
    with engine.begin() as cx:
        cx.execute(text("UPDATE mail SET estado='no enviado', log='Quedó en la cola antes de activar el envío real: para mandarlo pulsa Reenviar' "
                        "WHERE estado='pendiente' AND id <= :t"), {"t": tope})


class _Req:  # lo mínimo que piden los generadores de PDF (sin sesión ni navegador)
    query_params: dict = {}
    headers: dict = {}
    cookies: dict = {}
    base_url = "http://127.0.0.1:8000/"


def _adjuntos(m) -> list[tuple[str, bytes]]:
    """PDF del recibo o de la factura, como los genera la app (igual que al abrirlos en Facturas)."""
    import re
    from . import plantillas
    pedidos = []
    fid = int(m.get("facturaid") or 0)
    out = []
    for a in [x.strip() for x in (m.get("adjunto") or "").split(",") if x.strip()]:
        if a.startswith("proforma:") and a[9:].isdigit():  # ERP › Proformas: el PDF de la proforma
            from . import proformas
            out.append(proformas.pdf_bytes(int(a[9:])))
            continue
        nom = a.rsplit("/", 1)[-1].lower()
        num = re.search(r"(\d+)", nom)
        if nom == "recibo" and fid:
            pedidos.append(("recibo", fid))
        elif nom == "factura" and fid:
            pedidos.append(("factura", fid))
        elif num and nom.startswith("recibo"):  # ruta de MikroWISP: Recibo-<operación>.pdf
            f2 = valor("SELECT nfactura FROM operaciones WHERE id=:i", i=int(num.group(1)))
            if f2:
                pedidos.append(("recibo", int(f2)))
        elif num and nom.startswith(("factura", "comprobante")):
            pedidos.append(("factura", int(num.group(1))))
    for cual, f in pedidos:
        r = (plantillas.recibo_pdf if cual == "recibo" else plantillas.factura_pdf)(_Req(), f)
        if getattr(r, "media_type", "") != "application/pdf":
            raise RuntimeError(f"no se pudo generar el PDF del {cual} {f}")
        out.append((f"{'Recibo' if cual == 'recibo' else 'Factura'}-{f:08d}.pdf", r.body))
    return out


def enviar_cola():
    _asunto_ancho()
    c = _conf()
    if (c.get("correo_envio_real") or "") != "si":
        if c.get("correo_envio_desde"):
            crud.ajustes_guardar({"correo_envio_desde": ""})
        return 0
    desde = c.get("correo_envio_desde") or ""
    if not desde.isdigit():  # recién encendido: lo que ya estaba en la cola no sale
        tope = int(valor("SELECT COALESCE(MAX(id), 0) FROM mail") or 0)
        crud.ajustes_guardar({"correo_envio_desde": str(tope)})
        _marcar_viejos(tope)
        return 0
    _marcar_viejos(int(desde))
    if (c.get("correo_autentificacion") or "0") == "1" or not c.get("correo_host") or not c.get("correo_user"):
        return 0
    cupo = _cupo(c)
    if not cupo:
        return 0
    cola = filas("SELECT * FROM mail WHERE estado='pendiente' AND id > :d AND maildestino LIKE '%@%' ORDER BY id LIMIT :n", d=int(desde), n=cupo)
    if not cola:
        return 0
    n = 0
    try:
        srv = _servidor(c)
    except Exception as e:  # noqa: BLE001  (servidor caído o clave mala: se reintenta en la próxima vuelta)
        with engine.begin() as cx:
            cx.execute(text("UPDATE mail SET log=:l WHERE id IN :ids".replace(":ids", "(" + ",".join(str(int(m["id"])) for m in cola) + ")")),
                       {"l": f"Sin conexión con el servidor de correo: {type(e).__name__}"[:250]})
        return 0
    with srv:
        for m in cola:
            motivo = _ya_pagado(int(m["id"]))
            if motivo:  # aviso de cobro cuyo recibo se pagó mientras esperaba en la cola
                with engine.begin() as cx:
                    cx.execute(text("UPDATE mail SET estado='cancelado', log=:l WHERE id=:i"), {"l": motivo, "i": int(m["id"])})
                continue
            try:
                srv.send_message(_mensaje(c, m))
                est, log = "enviado", f"Enviado por {c.get('correo_host')} el {datetime.now():%d/%m/%Y %H:%M}"
                n += 1
            except smtplib.SMTPRecipientsRefused:
                est, log = "error", "El servidor rechazó la dirección de destino"
            except Exception as e:  # noqa: BLE001
                est, log = "error", f"No se pudo enviar: {type(e).__name__}: {str(e)[:150]}"
            with engine.begin() as cx:
                cx.execute(text("UPDATE mail SET estado=:e, log=:l, enviado=IF(:e='enviado', NOW(), enviado) WHERE id=:i"),
                           {"e": est, "l": log[:250], "i": int(m["id"])})
    return n


def _ya_pagado(mid: int) -> str:
    """Motivo para no mandar un correo de cobro (nueva factura, recordatorio, suspendido) si su recibo ya está pagado."""
    from .notificar import ya_pagado
    return ya_pagado(mid, "correo")


# ---------------------------------------------------------------- rebotes (Julio 24/12): se leen del buzón del remitente
REBOTE_CADA = 600  # segundos
_ULT_REBOTE = [0.0]


def _motivo_rebote(status: str, diag: str) -> str:
    st, d = (status or "").strip(), (diag or "").lower()
    if st.startswith("5.1.1") or "user unknown" in d or "does not exist" in d or "no such user" in d or "550 5.1.1" in d:
        return "La cuenta de correo ya no existe"
    if st.startswith("5.2.2") or "mailbox full" in d or "quota" in d or "552" in d:
        return "Buzón lleno"
    if st.startswith(("5.1.2", "5.4.4")) or "domain" in d and ("not found" in d or "no mx" in d or "does not exist" in d):
        return "El dominio del correo no existe"
    if st.startswith("5.7") or "spam" in d or "blocked" in d or "policy" in d:
        return "El servidor de destino lo rechazó (filtro de spam o política)"
    if st.startswith("4"):
        return ""  # demora temporal: el servidor sigue intentando, no es rebote
    return ("Rebotó: " + (diag or status or "sin detalle").strip())[:180]


def _datos_rebote(raw: bytes) -> dict | None:
    """Del aviso del servidor (DSN) saca destinatario, motivo y Nº de correo. None si no es un rebote definitivo."""
    import email
    import re
    from email import policy
    msg = email.message_from_bytes(raw, policy=policy.compat32)
    de = (msg.get("From") or "").lower()
    tipo = (msg.get_content_type() or "").lower()
    es_dsn = tipo == "multipart/report" or "mailer-daemon" in de or "postmaster" in de or "mail delivery" in de
    if not es_dsn:
        return None
    texto = raw.decode("utf-8", "replace")
    accion = re.search(r"(?im)^Action:\s*(\S+)", texto)
    if accion and accion.group(1).lower() not in ("failed",):
        return None  # «delayed» u otros avisos: no es rebote definitivo
    status = (re.search(r"(?im)^Status:\s*([245]\.\d+\.\d+)", texto) or [None, ""])[1]
    diag = (re.search(r"(?im)^Diagnostic-Code:\s*(?:smtp;)?\s*(.+)$", texto) or [None, ""])[1]
    rcpt = (re.search(r"(?im)^(?:Final|Original)-Recipient:\s*(?:rfc822;)?\s*(\S+@\S+)", texto) or [None, ""])[1] or (msg.get("X-Failed-Recipients") or "")
    motivo = _motivo_rebote(status, diag)
    if not motivo:
        return None
    mid = re.search(r"iw-mail-(\d+)\.", texto)
    return {"mid": int(mid.group(1)) if mid else 0, "rcpt": rcpt.strip().strip("<>;").lower(), "motivo": motivo,
            "fecha": msg.get("Date") or ""}


def leer_rebotes(forzar: bool = False) -> int:
    """Cada 10 min lee (solo lectura, no marca nada en el buzón) los avisos de rebote que llegan al buzón del remitente
    por IMAP y deja esos correos como «rebotado» con el motivo. Devuelve cuántos marcó."""
    import imaplib
    import re
    import time
    if not forzar and time.time() - _ULT_REBOTE[0] < REBOTE_CADA:
        return 0
    _ULT_REBOTE[0] = time.time()
    c = _conf()
    if (c.get("correo_envio_real") or "") != "si" or not c.get("correo_host") or not c.get("correo_user"):
        return 0
    extra = crud.ajustes_leer(["correo_imap_host", "correo_rebote_uid"])
    host = (extra.get("correo_imap_host") or re.sub(r"^smtp", "imap", c["correo_host"].strip())).strip()
    ultimo = int(extra.get("correo_rebote_uid") or 0)
    n, error, tope = 0, "", ultimo
    try:
        with imaplib.IMAP4_SSL(host, 993, timeout=25) as im:
            im.login(c.get("correo_user") or "", c.get("correo_pass") or "")
            im.select("INBOX", readonly=True)
            if ultimo:
                typ, dat = im.uid("search", None, f"UID {ultimo + 1}:*")
            else:  # la primera vez: solo los últimos 3 días
                typ, dat = im.uid("search", None, "SINCE", (datetime.now() - timedelta(days=3)).strftime("%d-%b-%Y"))
            uids = [int(x) for x in (dat[0] or b"").split() if int(x) > ultimo][:300]
            for uid in uids:
                tope = max(tope, uid)
                typ, d = im.uid("fetch", str(uid), "(RFC822)")
                raw = next((x[1] for x in d or [] if isinstance(x, tuple)), b"")
                r = _datos_rebote(raw) if raw else None
                if not r:
                    continue
                mid = r["mid"]
                if not mid and r["rcpt"]:  # sin Message-ID nuestro: el último correo enviado a esa dirección en 7 días
                    mid = int(valor("SELECT id FROM mail WHERE estado='enviado' AND maildestino LIKE :d AND enviado >= :f "
                                    "ORDER BY id DESC LIMIT 1", d=f"%{r['rcpt']}%", f=datetime.now() - timedelta(days=7)) or 0)
                if mid:
                    with engine.begin() as cx:
                        n += cx.execute(text("UPDATE mail SET estado='rebotado', log=:l WHERE id=:i AND estado<>'rebotado'"),
                                        {"l": f"{r['motivo']} · aviso de rebote {datetime.now():%d/%m %H:%M}"[:250], "i": mid}).rowcount
    except Exception as e:  # noqa: BLE001
        error = f"No se pudo leer el buzón ({host}): {type(e).__name__}: {str(e)[:120]}"
    crud.ajustes_guardar({"correo_rebote_uid": str(tope), "correo_rebote_ult": f"{datetime.now():%d/%m/%Y %H:%M}", "correo_rebote_error": error})
    return n


def correos_malos(cliente: int) -> list[str]:
    """Direcciones de este cliente que rebotaron 2 veces o más (para marcarlas en la ficha y corregirlas)."""
    return [x["maildestino"] for x in filas("SELECT maildestino, COUNT(*) n FROM mail WHERE userid=:c AND estado='rebotado' "
                                            "GROUP BY maildestino HAVING n >= 2", c=cliente)]


_ANCHO = [False]


def _asunto_ancho():
    """El asunto cabía solo en 50 letras y se cortaba: se amplía una vez (cambio en línea, no bloquea la tabla)."""
    if _ANCHO[0]:
        return
    _ANCHO[0] = True
    try:
        if int(valor("SELECT CHARACTER_MAXIMUM_LENGTH FROM information_schema.columns WHERE table_schema=DATABASE() "
                     "AND table_name='mail' AND column_name='asunto'") or 250) < 250:
            with engine.begin() as cx:
                cx.execute(text("ALTER TABLE mail MODIFY asunto VARCHAR(250) NOT NULL, ALGORITHM=INPLACE, LOCK=NONE"))
    except Exception:  # noqa: BLE001
        pass
