"""SMS a clientes y al personal por el gateway activo de Ajustes › SMS (hoy: Gateway Genérico, sms.inventa.red).

- `encolar` deja el SMS en smsmensajes como 'pendiente' (igual que MikroWISP).
- `enviar` lo manda ya por el gateway genérico: URL + Parámetros con {destinatario} y {mensaje}, GET o POST,
  y el token Bearer si está puesto.
- Los WhatsApp (proveedor 12) y Telegram (20) de la misma tabla los despacha notificar.tick().
- La cola se despacha sola cada 30 s si está encendido «Enviar la cola automáticamente» (iw_ajustes sms_envio_auto).
  Solo se mandan los pendientes de las últimas 48 h (lo más viejo queda como estaba: no se envían avisos atrasados).
"""
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from sqlalchemy import text

from .db import engine, fila, filas, valor


def encolar(cliente: int, numero: str, mensaje: str) -> int:
    ahora = datetime.now()
    with engine.begin() as c:
        return c.execute(text("INSERT INTO smsmensajes (user, enviado, ndestino, stado, mensaje, proveedor, error, adjunto, creado, w, archivo) "
                              "VALUES (:u, :a, :n, 'pendiente', :m, 3, '', '', :a, 0, '')"),
                         {"u": cliente, "a": ahora, "n": numero, "m": mensaje}).lastrowid


def _gateway() -> dict | None:
    g = fila("SELECT * FROM smsconfig WHERE state='on' ORDER BY id LIMIT 1")
    return g if g and int(g["id"]) == 3 else None


def _numero(n: str) -> str:
    """Celular a 9 dígitos. Si la ficha tiene dos números («999888777 / 988777666») se usa el primer celular válido."""
    sep = r"[\s\u00a0.()-]*"
    m = re.search(rf"(?<!\d)(?:51{sep})?(9\d\d){sep}(\d{{3}}){sep}(\d{{3}})(?!\d)", str(n or ""))
    if m:
        return "".join(m.groups())
    d = "".join(ch for ch in str(n or "") if ch.isdigit())
    if len(d) == 11 and d.startswith("51"):  # la plantilla del gateway ya antepone 51
        d = d[2:]
    return d


CANALES = {"sms": ("SMS", 3), "wa": ("WhatsApp", 12), "telegram": ("Telegram", 20)}


def enviar_uno(cliente: int, numero: str, mensaje: str, canal: str = "sms", nombre: str = "", archivo: str = "") -> tuple[bool, str]:
    """Envío individual (lo pide una persona desde la ficha o con «Volver enviar»): sale en el momento, sin depender de la cola
    automática, y guarda el resultado real. Devuelve (ok, detalle)."""
    from . import notificar as nt
    msj = nt._lat1(mensaje)[:1000]
    with engine.begin() as c:  # «enviando»: la cola automática no lo toma
        mid = c.execute(text("INSERT INTO smsmensajes (user, enviado, ndestino, stado, mensaje, proveedor, error, adjunto, creado, w, archivo) "
                             "VALUES (:u, NOW(), :n, 'enviando', :m, :p, '', '', NOW(), 0, :a)"),
                        {"u": cliente, "n": (numero or "")[:150], "m": msj, "p": CANALES[canal][1], "a": archivo or ""}).lastrowid
    try:
        if canal == "wa":
            ok, det = nt.enviar_wa(numero, msj, nombre, archivo or "", int(mid))
        elif canal == "telegram":
            ok, det = nt.enviar_tg(numero, msj)
        else:
            ok, det = enviar(numero, msj, f"inventaisp-sms-{mid}")
    except Exception as e:  # noqa: BLE001
        ok, det = False, f"No se pudo enviar: {type(e).__name__}"
    with engine.begin() as c:
        c.execute(text("UPDATE smsmensajes SET stado=:s, error=:e, enviado=NOW() WHERE id=:i"),
                  {"s": "enviado" if ok else "error", "e": "" if ok else det[:500], "i": mid})
    if not ok and det.startswith("HTTP 5"):
        det = f"el proveedor respondió con una falla propia ({det[:60].rstrip(': ')})"
    return ok, det


def enviar(numero: str, mensaje: str, clave: str = "") -> tuple[bool, str]:
    """Manda un SMS por el gateway genérico. Devuelve (ok, respuesta del gateway)."""
    g = _gateway()
    if not g:
        return False, "No hay gateway genérico activo (Ajustes › SMS)"
    num = _numero(numero)
    if len(num) < 9:
        return False, f"Número no válido: {numero}"
    lim = int(g.get("limite") or 0)
    msg = mensaje[:lim] if lim else mensaje
    pares = []
    for parte in (g.get("userapi") or "").split("&"):
        k, _, v = parte.partition("=")
        if k:
            pares.append((k, v.replace("{destinatario}", num).replace("{mensaje}", msg)))
    cuerpo = urllib.parse.urlencode(pares)
    url = (g.get("url") or "").strip()
    cab = {"User-Agent": "InventaISP"}
    if clave:  # el gateway no duplica un mensaje que llega dos veces con la misma clave (reintentos)
        cab["Idempotency-Key"] = clave
    if (g.get("contrasenaapi") or "").strip():
        cab["Authorization"] = "Bearer " + g["contrasenaapi"].strip()
    if (g.get("metodo") or "GET").upper() == "POST":
        cab["Content-Type"] = "application/x-www-form-urlencoded"
        rq = urllib.request.Request(url, data=cuerpo.encode(), headers=cab)
    else:
        rq = urllib.request.Request(url + ("&" if "?" in url else "?") + cuerpo, headers=cab)
    try:
        with urllib.request.urlopen(rq, timeout=20) as r:
            resp, cod = r.read()[:500].decode("utf-8", "replace"), r.status
    except urllib.error.HTTPError as e:
        resp, cod = e.read()[:500].decode("utf-8", "replace"), e.code
    except Exception as e:  # noqa: BLE001
        return False, f"Sin conexión con el gateway: {type(e).__name__}: {str(e)[:150]}"
    ok = 200 <= cod < 300
    try:
        j = json.loads(resp)
        if isinstance(j, dict) and (j.get("ok") is False or j.get("success") is False or str(j.get("estado", "")).lower() == "error"):
            ok = False
    except ValueError:
        pass
    return ok, f"HTTP {cod}: {resp.strip()[:300]}"


def procesar_cola(maximo: int = 50) -> int:
    g = _gateway()
    if not g:
        return 0
    pausa = max(0, int(g.get("pausa") or 0))
    n = 0
    from .notificar import TG, WA, en_horario, ya_pagado
    for m in filas("SELECT id, ndestino, mensaje, w, adjunto FROM smsmensajes WHERE stado='pendiente' AND creado >= :d AND proveedor NOT IN (:wa, :tg) "
                   "AND (w<>1 OR :hor=1) ORDER BY id LIMIT :l",  # avisos automáticos (w=1): solo en el horario de Configuración de mensajes
                   d=datetime.now() - timedelta(hours=48), l=maximo, wa=WA, tg=TG, hor=int(en_horario())):
        pagado = ya_pagado(int(m["id"]), "sms") if (m["adjunto"] or "").startswith("auto:") else ""
        if pagado:  # aviso de cobro cuyo recibo se pagó mientras esperaba
            with engine.begin() as c:
                c.execute(text("UPDATE smsmensajes SET stado='cancelado', error=:e WHERE id=:i"), {"e": pagado, "i": m["id"]})
            continue
        ok, det = enviar(m["ndestino"], m["mensaje"], f"inventaisp-sms-{m['id']}")
        with engine.begin() as c:
            c.execute(text("UPDATE smsmensajes SET stado=:s, error=:e, enviado=NOW() WHERE id=:i"),
                      {"s": "enviado" if ok else "error", "e": "" if ok else det[:500], "i": m["id"]})
        n += 1
        if pausa:
            time.sleep(pausa)
    return n


def auto() -> bool:
    return (valor("SELECT valor FROM iw_ajustes WHERE clave='sms_envio_auto'") or "") == "on"


def _bucle():
    time.sleep(30)
    while True:
        try:
            if auto():
                procesar_cola()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(30)


def iniciar():
    threading.Thread(target=_bucle, daemon=True, name="sms-cola").start()
