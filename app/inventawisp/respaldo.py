"""Respaldos a Telegram y monitoreo de routers (Julio 17/12/2026).

Respaldo diario (Ajustes › Cloud › Telegram):
- Base de datos: la copia diaria de las 11:55 (/backups/Backup_inventawisp_*.sql.gz). Si pasa de 48 MB se manda en partes
  (unir con: cat archivo.part* > archivo.sql.gz).
- Cada MikroTik: export completo CON contraseñas (.rsc, show-sensitive) y backup binario SIN contraseña (.backup),
  dos archivos separados por router. Se guardan también en /backups/mikrotik/<fecha>/ (14 días).
- En Telegram quedan los últimos 7 días (Julio 23/12/2026): al llegar el respaldo nuevo se borran los anteriores.
  Ver limpiar_telegram().

Monitoreo: cada minuto se prueba la conexión API de cada router. Con 3 fallas seguidas queda DESCONECTADO: campana de
notificaciones, registro, Telegram y SMS al «Nº móvil Emisor/Router Caído» (Ajustes › General). Al volver, CONECTADO.
"""
import html
import json
import os
import socket
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import text

from .db import engine, fila, filas, una_vez, valor

DIR = Path("/backups")
LIMITE_TG = 48 * 1024 * 1024  # los bots de Telegram aceptan archivos de hasta 50 MB
DIAS_TG = 7  # días de respaldos que quedan en Telegram, contando el de hoy


# ---------------------------------------------------------------- configuración (tabla cloud, tipo 'telegram')
def preparar():
    if not valor("SELECT COUNT(*) FROM cloud WHERE tipo='telegram'"):
        with engine.begin() as c:
            c.execute(text("INSERT INTO cloud (tipo, estado, token, upbackup, uplog, upvisitadas, idcarpeta, tokenupdate, clienteid, clientesecret) "
                           "VALUES ('telegram', '', '', 'on', 'on', 'on', '', '', '', '')"))


def tabla_grupos():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_tg_grupos (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(80) NOT NULL DEFAULT '', "
                       "chat_id VARCHAR(40) NOT NULL UNIQUE, respaldos TINYINT NOT NULL DEFAULT 1, alertas TINYINT NOT NULL DEFAULT 1, "
                       "activo TINYINT NOT NULL DEFAULT 1, creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))
        # el grupo que se guardó antes en Cloud (un solo ID) pasa a la tabla de grupos
        viejo = c.execute(text("SELECT idcarpeta FROM cloud WHERE tipo='telegram' AND idcarpeta<>''")).scalar()
        if viejo:
            c.execute(text("INSERT IGNORE INTO iw_tg_grupos (nombre, chat_id) VALUES ('Respaldos', :g)"), {"g": viejo})
            c.execute(text("UPDATE cloud SET idcarpeta='' WHERE tipo='telegram'"))


@una_vez
def tabla_mensajes():
    """Respaldos enviados a Telegram: sin el id de cada mensaje no se pueden borrar después. Un «lote» es un respaldo en un
    grupo (varios mensajes si fue en partes); completo=1 si llegaron todas las partes."""
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_tg_mensajes (id INT AUTO_INCREMENT PRIMARY KEY, lote CHAR(32) NOT NULL, "
                       "chat_id VARCHAR(40) NOT NULL, mensaje BIGINT NOT NULL, tipo VARCHAR(10) NOT NULL, archivo VARCHAR(160) NOT NULL DEFAULT '', "
                       "routers TEXT, completo TINYINT NOT NULL DEFAULT 0, enviado DATETIME NOT NULL, borrado DATETIME NULL, "
                       "KEY pendientes (chat_id, tipo, borrado))"))


def grupos(para: str = "") -> list[dict]:
    """Grupos de Telegram. para='respaldos' o 'alertas': solo los activos que reciben eso."""
    tabla_grupos()
    w = f" WHERE activo=1 AND {para}=1" if para in ("respaldos", "alertas") else ""
    return filas(f"SELECT * FROM iw_tg_grupos{w} ORDER BY id")


def conf() -> dict:
    preparar()
    x = fila("SELECT * FROM cloud WHERE tipo='telegram' LIMIT 1") or {}
    return {"token": (x.get("token") or "").strip(), "chat": "", "activo": x.get("estado") == "on",
            "bd": x.get("upbackup") == "on", "routers": x.get("uplog") == "on", "alertas": x.get("upvisitadas") == "on",
            "hora": (x.get("clienteid") or "12:15").strip()[:5] or "12:15"}


# ---------------------------------------------------------------- Telegram
def _tg(token: str, metodo: str, datos: bytes, tipo: str, timeout: int = 60) -> dict:
    rq = urllib.request.Request(f"https://api.telegram.org/bot{token}/{metodo}", data=datos, headers={"Content-Type": tipo})
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode() or "{}")
        except Exception:  # noqa: BLE001
            return {"ok": False, "description": f"HTTP {e.code}"}


def tg_texto(texto: str, c: dict | None = None, chat: str = "") -> str:
    c = c or conf()
    chat = chat or c["chat"]
    if not (c["token"] and chat):
        return "Telegram sin configurar"
    r = _tg(c["token"], "sendMessage", urllib.parse.urlencode({"chat_id": chat, "text": texto, "parse_mode": "HTML",
                                                               "disable_web_page_preview": "true"}).encode(),
            "application/x-www-form-urlencoded", 15)
    nuevo = "" if r.get("ok") else _nuevo_id(chat, r)
    if nuevo and nuevo != chat:
        return tg_texto(texto, c, nuevo)
    return "" if r.get("ok") else (r.get("description") or "Telegram no aceptó el mensaje")


def _nuevo_id(chat: str, r: dict) -> str:
    """Un grupo básico pasa a supergrupo (y cambia de ID) al dar ciertos permisos de administrador. Telegram responde con el
    ID nuevo: se actualiza el grupo para que los respaldos y alertas sigan llegando. Vacío si no es ese caso."""
    nuevo = str((r.get("parameters") or {}).get("migrate_to_chat_id") or "")
    if nuevo:
        with engine.begin() as cx:
            cx.execute(text("UPDATE IGNORE iw_tg_grupos SET chat_id=:n WHERE chat_id=:v"), {"n": nuevo, "v": chat})
        from . import crud
        crud.log(0, 0, f"Telegram: el grupo {chat} pasó a supergrupo; su nuevo Chat ID es {nuevo}")
    return nuevo


def tg_archivo(nombre: str, datos: bytes, leyenda: str = "", c: dict | None = None, chat: str = "", ids: list | None = None) -> str:
    """Envía un archivo. En «ids» deja (chat, id del mensaje), para poder borrarlo después."""
    c = c or conf()
    chat = chat or c["chat"]
    lim = "----iw" + uuid.uuid4().hex
    cuerpo = b""
    for k, v in (("chat_id", chat), ("caption", leyenda[:1000]), ("parse_mode", "HTML")):
        cuerpo += f'--{lim}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    cuerpo += (f'--{lim}\r\nContent-Disposition: form-data; name="document"; filename="{nombre}"\r\n'
               f"Content-Type: application/octet-stream\r\n\r\n").encode() + datos + f"\r\n--{lim}--\r\n".encode()
    r = _tg(c["token"], "sendDocument", cuerpo, f"multipart/form-data; boundary={lim}", 300)
    nuevo = "" if r.get("ok") else _nuevo_id(chat, r)
    if nuevo and nuevo != chat:
        return tg_archivo(nombre, datos, leyenda, c, nuevo, ids)
    if r.get("ok") and ids is not None:
        ids.append((chat, int(r["result"]["message_id"])))
    return "" if r.get("ok") else (r.get("description") or "Telegram no aceptó el archivo")


def _enviar_grande(nombre: str, datos: bytes, leyenda: str, c: dict, tipo: str, routers: list[str] | None = None) -> list[str]:
    """Manda el archivo a cada grupo de respaldos; si pasa el límite de Telegram, en partes .part1, .part2...
    Cada mensaje queda anotado (tipo 'bd' o 'routers') y, si llegó completo, se borran los de más de DIAS_TG días."""
    errores = []
    if len(datos) <= LIMITE_TG:
        envios = [(nombre, datos, leyenda)]
    else:
        partes = [datos[i:i + LIMITE_TG] for i in range(0, len(datos), LIMITE_TG)]
        envios = [(f"{nombre}.part{i}", p, f"{leyenda}\nParte {i} de {len(partes)} · unir: cat {nombre}.part* &gt; {nombre}")
                  for i, p in enumerate(partes, 1)]
    for g in grupos("respaldos"):
        lote, chat, llegaron = uuid.uuid4().hex, g["chat_id"], 0
        for arch, d, ley in envios:
            ids: list = []
            e = tg_archivo(arch, d, ley, c, chat, ids)
            if e:
                errores.append(f"{g['nombre']} · {arch}: {e}")
                continue
            chat, mensaje = ids[0]
            llegaron += 1
            _anotar(lote, chat, mensaje, tipo, arch, routers)
        if llegaron == len(envios):
            errores += _completar_y_limpiar(lote, chat, tipo, g["nombre"], c)
    return errores


def _anotar(lote: str, chat: str, mensaje: int, tipo: str, archivo: str, routers: list[str] | None):
    tabla_mensajes()
    with engine.begin() as cx:
        cx.execute(text("INSERT INTO iw_tg_mensajes (lote, chat_id, mensaje, tipo, archivo, routers, enviado) VALUES (:l, :c, :m, :t, :a, :r, :f)"),
                   {"l": lote, "c": chat, "m": mensaje, "t": tipo, "a": archivo[:160], "r": json.dumps(routers or []), "f": datetime.now()})


def _completar_y_limpiar(lote: str, chat: str, tipo: str, grupo: str, c: dict) -> list[str]:
    """El respaldo nuevo llegó entero: recién ahí se borran los antiguos. Un problema al borrar no detiene los respaldos."""
    try:
        with engine.begin() as cx:
            cx.execute(text("UPDATE iw_tg_mensajes SET completo=1 WHERE lote=:l"), {"l": lote})
        e = limpiar_telegram(chat, tipo, c)
    except Exception as ex:  # noqa: BLE001
        e = type(ex).__name__
    return [f"{grupo} · no se pudieron borrar los respaldos antiguos: {e}"] if e else []


def _routers_actuales() -> set[str]:
    return ({f"clientes:{x['id']}" for x in filas("SELECT id FROM server")}
            | {f"respaldo:{x['id']}" for x in filas("SELECT id FROM iw_routers_respaldo WHERE activo=1")})


def _por_borrar(lotes: list[dict], actuales: set[str], hoy: date) -> list[dict]:
    """Lotes (del más nuevo al más antiguo) que ya se pueden borrar: los de hace DIAS_TG días o más, solo si después hay uno
    completo. Si un router vigente no salió en ningún respaldo posterior, se conserva el último que lo tiene."""
    limite = hoy - timedelta(days=DIAS_TG)
    cubiertos: set[str] = set()
    hay_nuevo, out = False, []
    for x in lotes:
        suyos = set(x["routers"]) & actuales
        if hay_nuevo and x["enviado"].date() <= limite and suyos <= cubiertos:
            out.append(x)
        if x["completo"]:
            hay_nuevo = True
            cubiertos |= suyos
    return out


def limpiar_telegram(chat: str, tipo: str, c: dict) -> str:
    """Borra del grupo los respaldos antiguos de ese tipo. Solo toca mensajes anotados en iw_tg_mensajes (nunca alertas ni lo que
    escriben las personas). Telegram exige que el bot sea administrador con «Eliminar mensajes» para borrar pasadas 48 horas;
    lo que no se pudo borrar queda pendiente y se reintenta con el siguiente respaldo. Devuelve el error, o vacío."""
    lotes: dict[str, dict] = {}
    for m in filas("SELECT id, lote, mensaje, routers, completo, enviado FROM iw_tg_mensajes "
                   "WHERE chat_id=:c AND tipo=:t AND borrado IS NULL ORDER BY id DESC", c=chat, t=tipo):
        x = lotes.setdefault(m["lote"], {"routers": json.loads(m["routers"] or "[]"), "completo": m["completo"],
                                         "enviado": m["enviado"], "mensajes": []})
        x["mensajes"].append(m)
    error = ""
    for x in _por_borrar(list(lotes.values()), _routers_actuales() if tipo == "routers" else set(), date.today()):
        for m in x["mensajes"]:
            r = _tg(c["token"], "deleteMessage", urllib.parse.urlencode({"chat_id": chat, "message_id": m["mensaje"]}).encode(),
                    "application/x-www-form-urlencoded", 15)
            det = r.get("description") or ""
            if r.get("ok") or "message to delete not found" in det:  # ya lo borró alguien a mano
                with engine.begin() as cx:
                    cx.execute(text("UPDATE iw_tg_mensajes SET borrado=:f WHERE id=:i"), {"f": datetime.now(), "i": m["id"]})
            else:
                error = det or "Telegram no aceptó el borrado"
                if "can't be deleted" in error or "not enough rights" in error:
                    error = "el bot debe ser administrador del grupo con permiso «Eliminar mensajes»"
    return error


_ESTADO: dict[tuple[str, str], tuple[float, str]] = {}
FUERA = ("bot was kicked", "bot is not a member", "chat not found", "group chat was deactivated")


def estado_bot(token: str, chat: str) -> str:
    """Situación del bot en un grupo: 'admin' (administrador con «Eliminar mensajes»), 'miembro' (no puede borrar), 'fuera' (lo
    expulsaron, o el Chat ID no existe) o '' si no se pudo consultar. Se recuerda un minuto para no frenar la página."""
    k = (token, chat)
    t, e = _ESTADO.get(k, (0, ""))
    if e and time.time() - t < 60:
        return e
    try:
        r = _tg(token, "getChatMember", urllib.parse.urlencode({"chat_id": chat, "user_id": token.split(":")[0]}).encode(),
                "application/x-www-form-urlencoded", 5)
    except (OSError, ValueError):
        return ""
    if r.get("ok"):
        m = r["result"]
        e = ("fuera" if m.get("status") in ("left", "kicked")
             else "admin" if m.get("status") == "administrator" and m.get("can_delete_messages") else "miembro")
    else:
        e = "fuera" if any(x in (r.get("description") or "") for x in FUERA) else ""
    if e:
        _ESTADO[k] = (time.time(), e)
    return e


def detectar_grupos(token: str) -> tuple[dict[str, str], str]:
    """Grupos donde está este bot: {chat_id: nombre} y el error, si hubo. Telegram entrega los mensajes pendientes de 100 en 100, del
    más antiguo al más nuevo, y al pedir la página siguiente descarta la anterior: por eso se leen todas y lo visto se
    guarda (iw_erp_tg_vistos, la misma lista de Ajustes › Alertas ventas), así una pantalla no le quita grupos a la otra."""
    from . import crud
    vistos = json.loads(crud.ajustes_leer(["iw_erp_tg_vistos"])["iw_erp_tg_vistos"] or "{}")
    ahora: set[str] = set()
    datos, error = b"", ""
    try:
        for _ in range(100):
            r = _tg(token, "getUpdates", datos, "application/x-www-form-urlencoded", 15)
            if not r.get("ok"):
                error = r.get("description") or "Telegram no respondió"
                break
            lista = r.get("result") or []
            for u in lista:
                for k in ("message", "my_chat_member", "channel_post", "edited_message"):
                    m = u.get(k) or {}
                    ch = m.get("chat") or {}
                    if ch.get("type") not in ("group", "supergroup", "channel"):
                        continue
                    gid = str(ch["id"])
                    if m.get("migrate_to_chat_id"):  # pasó a supergrupo: llega también con su ID nuevo
                        vistos.pop(gid, None)
                        ahora.discard(gid)
                    elif (m.get("new_chat_member") or {}).get("status") in ("left", "kicked"):  # sacaron al bot
                        ahora.discard(gid)
                    else:
                        vistos[gid] = (ch.get("title") or "")[:80]
                        ahora.add(gid)
            if len(lista) < 100:
                break
            datos = urllib.parse.urlencode({"offset": int(lista[-1]["update_id"]) + 1}).encode()
    except (OSError, ValueError) as e:
        error = f"Sin conexión con Telegram: {type(e).__name__}"
    finally:
        crud.ajustes_guardar({"iw_erp_tg_vistos": json.dumps(vistos, ensure_ascii=False)})
    # lo recordado de antes puede ser de otro bot, o ya haber salido: solo cuenta si este bot sigue adentro
    return {g: n for g, n in vistos.items() if g in ahora or estado_bot(token, g) in ("admin", "miembro")}, error


def _avisar_sin_envio(motivo: str, c: dict):
    """El respaldo no llegó a Telegram: campana, registro y grupos de alertas."""
    from . import crud
    titulo = "Respaldo sin enviar a Telegram"
    with engine.begin() as cx:
        cx.execute(text("INSERT INTO noticenter (detalle, tipo, titulo, link, portal, idsoporte, idreporte, cliente) "
                        "VALUES (:d, 0, :t, '/ajustes/cloud', 0, 0, 0, 0)"), {"d": f"{motivo} Revisa Ajustes › Cloud."[:250], "t": titulo})
    crud.log(0, 0, f"{titulo}: {motivo}")
    if c["alertas"]:
        for g in grupos("alertas"):
            tg_texto(f"🟠 <b>{titulo}</b>\n{html.escape(motivo)}", c, g["chat_id"])


# ---------------------------------------------------------------- respaldos
def ultima_bd() -> Path | None:
    arch = sorted(DIR.glob("Backup_inventawisp_*.sql.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    return arch[0] if arch else None


def _nombre(nodo: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in nodo)


def respaldar_routers(enviar: bool, c: dict) -> tuple[list[str], list[str]]:
    """Respaldo de todos los routers (los de clientes y los «solo respaldo»), unidos en UN solo .zip
    (por router: .rsc con contraseñas y .backup sin clave), que se guarda en el servidor y se envía en un solo mensaje."""
    import io
    import zipfile
    from . import mikrotik as mk
    hoy = datetime.now()
    carpeta = DIR / "mikrotik"
    carpeta.mkdir(parents=True, exist_ok=True)
    mk.tabla_respaldo()
    lista = ([("clientes", int(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
             + [("respaldo", int(x["id"]), x["nombre"]) for x in filas("SELECT id, nombre FROM iw_routers_respaldo WHERE activo=1 ORDER BY id")])
    hechos, claves, errores = [], [], []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for tipo, rid, nombre in lista:
            base = f"iw_respaldo_{_nombre(nombre)}_{hoy:%Y-%m-%d_%H%M}"
            try:
                api = mk.conectar(rid) if tipo == "clientes" else mk.conectar_respaldo(rid)
                try:
                    archivos = api.respaldo(base)
                finally:
                    api.cerrar()
            except Exception as e:  # noqa: BLE001
                errores.append(f"{nombre}: {type(e).__name__}: {str(e)[:120]}")
                continue
            for arch, datos in archivos.items():
                z.writestr(f"{_nombre(nombre)}/{arch}", datos)
            hechos.append(nombre)
            claves.append(f"{tipo}:{rid}")
    zip_nombre = f"respaldo_routers_{hoy:%Y-%m-%d_%H%M}.zip"
    datos = buf.getvalue()
    if hechos:
        (carpeta / zip_nombre).write_bytes(datos)
        if enviar:
            leyenda = (f"🛜 <b>Respaldo de {len(hechos)} router{'es' if len(hechos) != 1 else ''}</b> · {hoy:%d/%m/%Y %H:%M} · {len(datos) / 1048576:.1f} MB\n"
                       f"Cada carpeta: .rsc (export con contraseñas) y .backup (sin clave)\n{', '.join(hechos)}"
                       + (f"\n⚠️ Sin respaldo: {', '.join(e.split(':')[0] for e in errores)}" if errores else ""))
            errores += _enviar_grande(zip_nombre, datos, leyenda, c, "routers", claves)
    # se guardan 14 días (también las carpetas por día del formato anterior)
    for d in carpeta.iterdir():
        try:
            if d.stat().st_mtime < (hoy - timedelta(days=14)).timestamp():
                if d.is_dir():
                    for f in d.iterdir():
                        f.unlink()
                    d.rmdir()
                else:
                    d.unlink()
        except OSError:
            pass
    return hechos, errores


def ejecutar(por: str = "automático") -> dict:
    """Respaldo completo: base de datos y MikroTik, a Telegram según los interruptores de Ajustes › Cloud › Telegram."""
    from . import crud
    c = conf()
    toca = c["activo"] and bool(c["token"]) and (c["bd"] or c["routers"])
    enviar = toca and bool(grupos("respaldos"))
    res = {"bd": "", "routers": [], "errores": []}
    if enviar and c["bd"]:
        b = ultima_bd()
        if b:
            leyenda = f"🗄️ <b>Base de datos Inventa ISP</b> · {datetime.fromtimestamp(b.stat().st_mtime):%d/%m/%Y %H:%M} · {b.stat().st_size / 1048576:.1f} MB"
            res["errores"] += _enviar_grande(b.name, b.read_bytes(), leyenda, c, "bd")
            res["bd"] = b.name
        else:
            res["errores"].append("No hay copia de la base de datos en /backups")
    if c["routers"]:
        res["routers"], err = respaldar_routers(enviar, c)
        res["errores"] += err
    texto = (f"Respaldo {por}: " + (f"base {res['bd']}; " if res["bd"] else "") + f"{len(res['routers'])} MikroTik"
             + (" enviados a Telegram" if enviar else " guardados en el servidor (" + ("ningún grupo de Telegram recibe respaldos" if toca else "Telegram desactivado") + ")")
             + (f" · ERRORES: {'; '.join(res['errores'])[:600]}" if res["errores"] else ""))
    crud.log(0, 0, texto)
    fuera = [g["nombre"] for g in grupos("respaldos") if estado_bot(c["token"], g["chat_id"]) == "fuera"] if enviar else []
    if toca and (not enviar or fuera):
        try:
            _avisar_sin_envio(f"El bot ya no está en: {', '.join(fuera)}." if fuera else "Ningún grupo está marcado para recibir respaldos.", c)
        except Exception:  # noqa: BLE001 - el resultado del respaldo se guarda igual
            pass
    if enviar and res["errores"]:
        for g in grupos("respaldos"):
            tg_texto("⚠️ Respaldo con errores:\n" + "\n".join(res["errores"])[:3500], c, g["chat_id"])
    with engine.begin() as cx:
        cx.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES ('respaldo_ultimo', :v) ON DUPLICATE KEY UPDATE valor=:v"),
                   {"v": json.dumps({"fecha": datetime.now().isoformat(timespec="minutes"), "texto": texto}, ensure_ascii=False)})
    return res


# ---------------------------------------------------------------- monitoreo de routers
_fallas: dict[int, int] = {}


def _responde(host: str, puerto: int) -> bool:
    try:
        with socket.create_connection((host, puerto), timeout=5):
            return True
    except OSError:
        return False


def _avisar_router(sv: dict, caido: bool):
    from . import crud
    ip = (sv["ip"] or "").split(":")[0]
    titulo = f"Router {'desconectado' if caido else 'conectado'} - {ip} ({sv['nodo']})"
    with engine.begin() as c:
        if sv.get("id"):
            c.execute(text("UPDATE server SET estado=:e WHERE id=:i"), {"e": "DESCONECTADO" if caido else "CONECTADO", "i": sv["id"]})
        c.execute(text("INSERT INTO noticenter (detalle, tipo, titulo, link, portal, idsoporte, idreporte, cliente) "
                       "VALUES (:d, :t, :ti, '/red/routers', 0, 0, 0, 0)"),
                  {"d": f"{sv['nodo']} {'no responde' if caido else 'volvió a responder'} ({datetime.now():%d/%m/%Y %H:%M})",
                   "t": 0 if caido else 4, "ti": titulo})
    crud.log(0, 0, titulo)
    alertar(caido, sv["nodo"], ip)


def alertar(caido: bool, nodo: str, ip: str, prueba: bool = False) -> dict:
    """Alerta al personal por los canales de Ajustes › Configuración de mensajes (SMS, WhatsApp, correo y Telegram)."""
    from . import notificar
    try:
        res = notificar.alerta_router(caido, nodo, ip, prueba)
    except Exception:  # noqa: BLE001  (si falla la cola, Telegram igual sale)
        res = {"telegram": True}
    toca, res["telegram"] = res["telegram"], 0
    cf = conf()
    if toca and cf["activo"] and cf["alertas"] and cf["token"]:
        for g in grupos("alertas"):
            tit = f"Router {'desconectado' if caido else 'conectado'} - {ip} ({nodo})"
            if not tg_texto(("🧪 PRUEBA · " if prueba else "") + ("🔴 " if caido else "🟢 ") + f"<b>{tit}</b>\n{datetime.now():%d/%m/%Y %H:%M}", cf, g["chat_id"]):
                res["telegram"] += 1
    return res


def _avisar_respaldo(r: dict, caido: bool):
    """Router solo de respaldo: cambia su estado y avisa como los demás."""
    with engine.begin() as c:
        c.execute(text("UPDATE iw_routers_respaldo SET estado=:e WHERE id=:i"), {"e": "DESCONECTADO" if caido else "CONECTADO", "i": r["id"]})
    if r.get("alertas"):
        _avisar_router({"id": None, "nodo": r["nombre"], "ip": r["ip"]}, caido)


def revisar_routers():
    from . import mikrotik as mk
    mk.tabla_respaldo()
    for r in filas("SELECT id, nombre, ip, puerto, estado, alertas FROM iw_routers_respaldo WHERE activo=1"):
        k = f"r{r['id']}"
        if _responde(r["ip"].split(":")[0].strip(), int(r["puerto"])):
            _fallas[k] = 0
            if r["estado"] != "CONECTADO":
                _avisar_respaldo(r, False)
        else:
            _fallas[k] = _fallas.get(k, 0) + 1
            if _fallas[k] == 3 and r["estado"] != "DESCONECTADO":
                _avisar_respaldo(r, True)
    for sv in filas("SELECT id, nodo, ip, estado, mantenimiento FROM server ORDER BY id"):
        cr = mk.credenciales(int(sv["id"]))
        if not cr or int(sv["mantenimiento"] or 0):
            continue
        ok = _responde((sv["ip"] or "").split(":")[0], int(cr["puerto"]))
        if ok:
            _fallas[sv["id"]] = 0
            if sv["estado"] != "CONECTADO":
                _avisar_router(sv, False)
        else:
            _fallas[sv["id"]] = _fallas.get(sv["id"], 0) + 1
            if _fallas[sv["id"]] == 3 and sv["estado"] != "DESCONECTADO":
                _avisar_router(sv, True)


def actualizar_versiones():
    """Versión real de RouterOS de cada router (lo que muestra la lista de routers) y si está protegido."""
    from . import mikrotik as mk, proteger
    for r in filas("SELECT id FROM iw_routers_respaldo WHERE activo=1"):
        try:
            api = mk.conectar_respaldo(int(r["id"]))
            try:
                v = (api.leer("/system/resource/print", "=.proplist=version,board-name") or [{}])[0]
            finally:
                api.cerrar()
            with engine.begin() as c:
                c.execute(text("UPDATE iw_routers_respaldo SET version=:v, modelo=:m, estado='CONECTADO' WHERE id=:i"),
                          {"v": v.get("version", ""), "m": v.get("board-name", ""), "i": r["id"]})
        except Exception:  # noqa: BLE001
            pass
    for sv in filas("SELECT id FROM server"):
        try:
            api = mk.conectar(int(sv["id"]))
            try:
                v = (api.leer("/system/resource/print", "=.proplist=version,board-name") or [{}])[0]
                try:  # corazón de la lista de routers (solo lectura)
                    proteger.comprobar(int(sv["id"]), api)
                except Exception:  # noqa: BLE001 - queda lo último guardado, que vence solo
                    pass
            finally:
                api.cerrar()
            with engine.begin() as c:
                c.execute(text("UPDATE server SET version=:v, modelo=IF(:m<>'', :m, modelo) WHERE id=:i"),
                          {"v": v.get("version", ""), "m": v.get("board-name", ""), "i": sv["id"]})
        except Exception:  # noqa: BLE001
            pass


def _bucle():
    time.sleep(40)
    vuelta = 0
    while True:
        try:
            revisar_routers()
            if vuelta % 60 == 0:
                actualizar_versiones()
            c = conf()
            hoy = date.today().isoformat()
            ult = json.loads(valor("SELECT valor FROM iw_ajustes WHERE clave='respaldo_ultimo'") or "{}").get("fecha", "")
            if (c["activo"] or c["routers"]) and datetime.now().strftime("%H:%M") >= c["hora"] and not ult.startswith(hoy):
                ejecutar()
        except Exception:  # noqa: BLE001
            pass
        try:
            if vuelta % 15 == 0:  # usuarios de MikroTik desactivados por «Reemplazar»: intentos de ingreso y plazo
                from . import router_retiro
                router_retiro.vigilar()
        except Exception:  # noqa: BLE001
            pass
        vuelta += 1
        time.sleep(60)


def iniciar():
    threading.Thread(target=_bucle, daemon=True, name="respaldo-monitor").start()
