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
    real = forzar or (valor("SELECT valor FROM iw_ajustes WHERE clave='correo_recuperar_real'") or "") == "on"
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
        base = str(request.base_url).rstrip("/")
        enlace = f"{base}/login/restablecer?t={token}"
        cuerpo = (f'<div style="font-family:Arial,sans-serif;font-size:14px;color:#333;max-width:520px">'
                  f'<p>Hola <b>{op["nombre"] or op["username"]}</b>,</p><p>Recibimos una solicitud para restablecer la contraseña de tu usuario '
                  f'<b>{op["username"]}</b> en InventaWISP.</p><p style="text-align:center;margin:26px 0"><a href="{enlace}" style="background:#348fe2;'
                  f'color:#fff;padding:12px 22px;border-radius:24px;text-decoration:none;font-weight:bold">Crear nueva contraseña</a></p>'
                  f'<p style="font-size:12px;color:#777">El enlace vence en 1 hora y solo sirve una vez. Si no lo pediste, ignora este correo.</p></div>')
        estado = _enviar(correo, "Recuperar contraseña - InventaWISP", cuerpo)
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
