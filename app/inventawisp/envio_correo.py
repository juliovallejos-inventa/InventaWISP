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
