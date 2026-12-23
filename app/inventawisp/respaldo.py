"""Respaldos a Telegram y monitoreo de routers (Julio 17/12/2026).

Respaldo diario (Ajustes › Cloud › Telegram):
- Base de datos: la copia diaria de las 11:55 (/backups/Backup_inventawisp_*.sql.gz). Si pasa de 48 MB se manda en partes
  (unir con: cat archivo.part* > archivo.sql.gz).
- Cada MikroTik: export completo CON contraseñas (.rsc, show-sensitive) y backup binario SIN contraseña (.backup),
  dos archivos separados por router. Se guardan también en /backups/mikrotik/<fecha>/ (14 días).

Monitoreo: cada minuto se prueba la conexión API de cada router. Con 3 fallas seguidas queda DESCONECTADO: campana de
notificaciones, registro, Telegram y SMS al «Nº móvil Emisor/Router Caído» (Ajustes › General). Al volver, CONECTADO.
"""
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

from .db import engine, fila, filas, valor

DIR = Path("/backups")
LIMITE_TG = 48 * 1024 * 1024  # los bots de Telegram aceptan archivos de hasta 50 MB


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
    return "" if r.get("ok") else (r.get("description") or "Telegram no aceptó el mensaje")


def tg_archivo(nombre: str, datos: bytes, leyenda: str = "", c: dict | None = None, chat: str = "") -> str:
    c = c or conf()
    chat = chat or c["chat"]
    lim = "----iw" + uuid.uuid4().hex
    cuerpo = b""
    for k, v in (("chat_id", chat), ("caption", leyenda[:1000]), ("parse_mode", "HTML")):
        cuerpo += f'--{lim}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    cuerpo += (f'--{lim}\r\nContent-Disposition: form-data; name="document"; filename="{nombre}"\r\n'
               f"Content-Type: application/octet-stream\r\n\r\n").encode() + datos + f"\r\n--{lim}--\r\n".encode()
    r = _tg(c["token"], "sendDocument", cuerpo, f"multipart/form-data; boundary={lim}", 300)
    return "" if r.get("ok") else (r.get("description") or "Telegram no aceptó el archivo")


def _enviar_grande(nombre: str, datos: bytes, leyenda: str, c: dict) -> list[str]:
    """Manda el archivo a cada grupo de respaldos; si pasa el límite de Telegram, en partes .part1, .part2..."""
    errores = []
    for g in grupos("respaldos"):
        if len(datos) <= LIMITE_TG:
            e = tg_archivo(nombre, datos, leyenda, c, g["chat_id"])
            if e:
                errores.append(f"{g['nombre']} · {nombre}: {e}")
            continue
        partes = [datos[i:i + LIMITE_TG] for i in range(0, len(datos), LIMITE_TG)]
        for i, p in enumerate(partes, 1):
            e = tg_archivo(f"{nombre}.part{i}", p, f"{leyenda}\nParte {i} de {len(partes)} · unir: cat {nombre}.part* &gt; {nombre}", c, g["chat_id"])
            if e:
                errores.append(f"{g['nombre']} · {nombre}.part{i}: {e}")
    return errores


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
    hechos, errores = [], []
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
    zip_nombre = f"respaldo_routers_{hoy:%Y-%m-%d_%H%M}.zip"
    datos = buf.getvalue()
    if hechos:
        (carpeta / zip_nombre).write_bytes(datos)
        if enviar:
            leyenda = (f"🛜 <b>Respaldo de {len(hechos)} router{'es' if len(hechos) != 1 else ''}</b> · {hoy:%d/%m/%Y %H:%M} · {len(datos) / 1048576:.1f} MB\n"
                       f"Cada carpeta: .rsc (export con contraseñas) y .backup (sin clave)\n{', '.join(hechos)}"
                       + (f"\n⚠️ Sin respaldo: {', '.join(e.split(':')[0] for e in errores)}" if errores else ""))
            errores += _enviar_grande(zip_nombre, datos, leyenda, c)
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
    enviar = c["activo"] and bool(c["token"]) and bool(grupos("respaldos"))
    res = {"bd": "", "routers": [], "errores": []}
    if enviar and c["bd"]:
        b = ultima_bd()
        if b:
            leyenda = f"🗄️ <b>Base de datos Inventa ISP</b> · {datetime.fromtimestamp(b.stat().st_mtime):%d/%m/%Y %H:%M} · {b.stat().st_size / 1048576:.1f} MB"
            res["errores"] += _enviar_grande(b.name, b.read_bytes(), leyenda, c)
            res["bd"] = b.name
        else:
            res["errores"].append("No hay copia de la base de datos en /backups")
    if c["routers"]:
        res["routers"], err = respaldar_routers(enviar, c)
        res["errores"] += err
    texto = (f"Respaldo {por}: " + (f"base {res['bd']}; " if res["bd"] else "") + f"{len(res['routers'])} MikroTik"
             + (" enviados a Telegram" if enviar else " guardados en el servidor (Telegram desactivado)")
             + (f" · ERRORES: {'; '.join(res['errores'])[:600]}" if res["errores"] else ""))
    crud.log(0, 0, texto)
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
