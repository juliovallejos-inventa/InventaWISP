"""Recuperar contraseña de operadores (como «Olvidaste tu contraseña? Click Aquí» de MikroWISP).

1. En el login se pide el correo del operador y una pregunta de seguridad (captcha simple).
2. Si el correo está en su cuenta (login.correo o login.mail) se arma un enlace firmado válido 1 hora.
3. El enlace abre /login/restablecer, donde se elige una contraseña nueva (bcrypt en iw_operador_clave).
   El enlace se invalida solo al cambiar la clave (la firma incluye parte del hash actual).

El correo se envía por el servidor SMTP de Ajustes > Servidor de correo SOLO si en iw_ajustes
'correo_recuperar_real' = 'on'. Mientras tanto queda registrado en iw_correos_sistema como pendiente.
"""
from __future__ import annotations

import hashlib
import os
import random

import bcrypt
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import text

from . import crud
from .db import engine, fila, valor

r = APIRouter()
_firma = URLSafeTimedSerializer(os.environ.get("APP_SECRET", "dev-inseguro"), salt="recuperar-clave")
_captcha = URLSafeTimedSerializer(os.environ.get("APP_SECRET", "dev-inseguro"), salt="captcha-login")
VALIDEZ = 3600


def _tabla() -> None:
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_correos_sistema (id INT AUTO_INCREMENT PRIMARY KEY, para VARCHAR(190), asunto VARCHAR(250), "
                       "cuerpo MEDIUMTEXT, estado VARCHAR(20), detalle VARCHAR(250), creado TIMESTAMP DEFAULT CURRENT_TIMESTAMP) "
                       "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))


def _huella(login_id: int) -> str:
    h = valor("SELECT hash FROM iw_operador_clave WHERE login_id=:i", i=login_id) or \
        valor("SELECT password FROM login WHERE id=:i", i=login_id) or ""
    return hashlib.sha256(str(h).encode()).hexdigest()[:16]


@r.get("/login/captcha")
def captcha():
    a, b = random.randint(2, 9), random.randint(1, 9)
    return JSONResponse({"pregunta": f"¿Cuánto es {a} + {b}?", "token": _captcha.dumps(a + b)})


def _enviar(para: str, asunto: str, cuerpo: str, forzar: bool = False) -> str:
    """Envía por SMTP si está habilitado; si no, queda como pendiente. Devuelve el estado."""
    _tabla()
    from .envio_correo import activo as _envio_on
    real = forzar or _envio_on() or (valor("SELECT valor FROM iw_ajustes WHERE clave='correo_recuperar_real'") or "") == "on"
    estado, detalle = "pendiente", "Envío real desactivado (Ajustes: correo_recuperar_real)"
    if real:
        import smtplib
        import ssl
        from email.message import EmailMessage
        g = crud.ajustes_leer(["correo_pass", "correo_host", "correo_port", "correo_user", "correo_secure", "correo_aun"])
        try:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = asunto, g["correo_user"], para
            msg.set_content("Abre este correo en un cliente que muestre HTML.")
            msg.add_alternative(cuerpo, subtype="html")
            seg = g.get("correo_secure") or "ssl"
            puerto = int(g.get("correo_port") or (465 if seg == "ssl" else 587))
            srv = smtplib.SMTP_SSL(g["correo_host"], puerto, timeout=20, context=ssl.create_default_context()) if seg == "ssl" \
                else smtplib.SMTP(g["correo_host"], puerto, timeout=20)
            with srv:
                if seg == "tls":
                    srv.starttls(context=ssl.create_default_context())
                if (g.get("correo_aun") or "true") == "true":
                    srv.login(g["correo_user"], g["correo_pass"])
                srv.send_message(msg)
            estado, detalle = "enviado", ""
        except Exception as e:  # noqa: BLE001
            estado, detalle = "error", f"{type(e).__name__}: {str(e)[:200]}"
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_correos_sistema (para, asunto, cuerpo, estado, detalle) VALUES (:p, :a, :b, :e, :d)"),
                  {"p": para, "a": asunto, "b": cuerpo, "e": estado, "d": detalle})
    return estado


LOGO = "https://inventa.pe/wp-content/themes/inventaV2/images/logo-inventa3.png"


def cuerpo_correo(op: dict, enlace: str) -> str:
    """Correo moderno (tablas e estilos en línea para que se vea bien en Gmail, Outlook y el celular)."""
    import html as _h
    emp = crud.ajustes_leer(["nombre_empresa", "telefono_empresa", "direccion_empresa"])
    nombre = _h.escape((op.get("nombre") or op.get("username") or "").split(" ")[0])
    usuario = _h.escape(op.get("username") or "")
    empresa = _h.escape(emp.get("nombre_empresa") or "Inventa Telecom")
    pie = " · ".join(_h.escape(x) for x in (emp.get("telefono_empresa"), emp.get("direccion_empresa")) if x)
    f = "font-family:'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
    return f"""<!doctype html><html><body style="margin:0;padding:0;background:#eef2f7">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#eef2f7;padding:32px 12px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:18px;overflow:hidden;box-shadow:0 12px 34px rgba(15,27,46,.12)">
 <tr><td style="height:6px;line-height:6px;font-size:0;background-color:#2a78d8;background-image:linear-gradient(90deg,#348fe2,#1f5fc4)">&nbsp;</td></tr>
 <tr><td style="padding:26px 32px 4px" align="center"><img src="{LOGO}" alt="Inventa" height="40" style="display:block;height:40px;border:0"></td></tr>
 <tr><td style="padding:36px 36px 8px;{f}" align="center">
  <div style="width:76px;height:76px;border-radius:50%;background:#e8f1fc;line-height:76px;font-size:36px;text-align:center">&#128274;</div>
  <h1 style="margin:22px 0 6px;font-size:24px;line-height:1.3;color:#14233a;font-weight:700">¿Olvidaste tu contraseña?</h1>
  <p style="margin:0;font-size:15px;color:#5b6b7c">No te preocupes, {nombre}. Te ayudamos a recuperarla.</p></td></tr>
 <tr><td style="padding:22px 40px 0;{f};font-size:14.5px;line-height:1.7;color:#3d4b5c" align="left">
  Recibimos una solicitud para restablecer la contraseña del usuario
  <span style="display:inline-block;background:#eef4fd;color:#1f5fc4;font-weight:700;border-radius:6px;padding:1px 8px">{usuario}</span>
  en <b>Inventa ISP</b>. Pulsa el botón para crear una nueva:</td></tr>
 <tr><td align="center" style="padding:28px 40px 8px">
  <a href="{enlace}" style="{f};display:inline-block;background:#2a78d8;background-image:linear-gradient(90deg,#348fe2,#1f5fc4);color:#ffffff;text-decoration:none;font-size:15px;font-weight:700;letter-spacing:.3px;padding:15px 34px;border-radius:30px;box-shadow:0 8px 20px rgba(31,95,196,.35)">Crear nueva contraseña</a></td></tr>
 <tr><td align="center" style="padding:10px 40px 0;{f};font-size:12.5px;color:#8a97a6">&#9201; El enlace vence en <b>1 hora</b> y solo se puede usar una vez.</td></tr>
 <tr><td style="padding:26px 40px 0"><div style="border-top:1px solid #e8edf3"></div></td></tr>
 <tr><td style="padding:18px 40px 0;{f};font-size:12.5px;line-height:1.6;color:#8a97a6">
  ¿El botón no funciona? Copia y pega este enlace en tu navegador:<br>
  <a href="{enlace}" style="color:#2a78d8;word-break:break-all;font-size:11.5px">{enlace}</a></td></tr>
 <tr><td style="padding:18px 40px 32px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff8e6;border-radius:12px"><tr><td style="padding:14px 16px;{f};font-size:12.5px;line-height:1.6;color:#7a5a12">
  &#128737; <b>¿No fuiste tú?</b> Ignora este correo: tu contraseña no cambiará. Por seguridad, nunca compartas este enlace.</td></tr></table></td></tr>
</table>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px"><tr><td align="center" style="padding:20px 12px;{f};font-size:11.5px;line-height:1.6;color:#94a1b0">
 <b style="color:#5b6b7c">{empresa}</b><br>{pie}<br>Este es un correo automático de Inventa ISP, por favor no lo respondas.</td></tr></table>
</td></tr></table></body></html>"""


@r.post("/login/recuperar")
async def recuperar(request: Request):
    f = await request.form()
    correo = (f.get("mail") or "").strip().lower()
    try:
        ok_cap = int(_captcha.loads(f.get("captcha_token") or "", max_age=900)) == int((f.get("captcha") or "x").strip())
    except (BadSignature, ValueError):
        ok_cap = False
    if not ok_cap:
        return JSONResponse({"estado": "error", "salida": "La respuesta de seguridad no es correcta"})
    if "@" not in correo:
        return JSONResponse({"estado": "error", "salida": "Escribe un correo válido"})
    op = fila("SELECT id, username, nombre FROM login WHERE estado=1 AND (LOWER(TRIM(correo))=:m OR LOWER(TRIM(mail))=:m) LIMIT 1", m=correo)
    if op:
        token = _firma.dumps({"i": int(op["id"]), "h": _huella(int(op["id"]))})
        base = (valor("SELECT valor FROM iw_ajustes WHERE clave='sistema_url'") or "").strip().rstrip("/") or str(request.base_url).rstrip("/")
        enlace = f"{base}/login/restablecer?t={token}"
        cuerpo = cuerpo_correo(op, enlace)
        estado = _enviar(correo, "Recuperar contraseña - Inventa ISP", cuerpo)
        crud.log(0, int(op["id"]), f"Recuperar contraseña solicitado para {op['username']} ({estado})")
    # mismo mensaje exista o no el correo (no revelar qué correos están registrados)
    return JSONResponse({"estado": "exito", "salida": "Si el correo está registrado en una cuenta, te enviamos un enlace para crear una nueva contraseña."})


def _op_de_token(t: str):
    try:
        d = _firma.loads(t or "", max_age=VALIDEZ)
    except SignatureExpired:
        return None, "El enlace venció. Vuelve a pedir uno desde «Olvidaste tu contraseña»."
    except BadSignature:
        return None, "El enlace no es válido."
    op = fila("SELECT id, username, nombre FROM login WHERE id=:i AND estado=1", i=int(d["i"]))
    if not op or d.get("h") != _huella(int(op["id"])):
        return None, "Este enlace ya se usó o no es válido."
    return op, ""


def _pagina(request: Request, **ctx):
    from .main import pagina
    from .main import _textos_login
    return pagina(request, "login_restablecer.html", tl=_textos_login(), **ctx)


@r.get("/login/restablecer", response_class=HTMLResponse)
def restablecer_form(request: Request, t: str = ""):
    op, error = _op_de_token(t)
    return _pagina(request, op=op, error=error, t=t)


@r.post("/login/restablecer")
async def restablecer(request: Request):
    f = await request.form()
    t = f.get("t") or ""
    op, error = _op_de_token(t)
    if not op:
        return _pagina(request, op=None, error=error, t=t)
    c1, c2 = f.get("clave") or "", f.get("clave2") or ""
    if len(c1) < 6:
        return _pagina(request, op=op, error="La contraseña debe tener al menos 6 caracteres.", t=t)
    if c1 != c2:
        return _pagina(request, op=op, error="Las contraseñas no coinciden.", t=t)
    h = bcrypt.hashpw(c1.encode(), bcrypt.gensalt()).decode()
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_operador_clave (login_id, hash) VALUES (:i, :h) ON DUPLICATE KEY UPDATE hash=:h"), {"i": op["id"], "h": h})
    crud.log(0, int(op["id"]), f"Contraseña restablecida por correo ({op['username']})")
    from urllib.parse import quote
    return RedirectResponse("/login?ok=" + quote("Contraseña actualizada. Ya puedes ingresar."), status_code=303)
