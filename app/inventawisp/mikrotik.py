"""Conexión a los MikroTik por la API de RouterOS, en MODO SOLO LECTURA.

- Las credenciales son propias de Inventa ISP (tabla iw_router_api), cifradas con la clave de la app.
  Las de MikroWISP (server.user/pass) están cifradas por MikroWISP y no se usan.
- Solo se permiten comandos de lectura (".../print" y "/system/resource/print"); cualquier otro se rechaza
  aquí mismo, aunque el usuario del router tuviera más permisos.
"""
import base64
import hashlib
import os
import socket
import ssl

from cryptography.fernet import Fernet
from sqlalchemy import text

from .db import engine, fila

_CLAVE = base64.urlsafe_b64encode(hashlib.sha256(("iw-mikrotik:" + os.environ.get("APP_SECRET", "")).encode()).digest())


def _f():
    return Fernet(_CLAVE)


def preparar():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_router_api (server_id INT PRIMARY KEY, usuario VARCHAR(80) NOT NULL, "
                       "clave TEXT NOT NULL, puerto INT NOT NULL DEFAULT 8728, usar_ssl TINYINT NOT NULL DEFAULT 0, "
                       "actualizado DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP)"))
        c.execute(text("ALTER TABLE iw_router_api ADD COLUMN IF NOT EXISTS wan VARCHAR(64) NOT NULL DEFAULT ''"))


def guardar_credenciales(server_id: int, usuario: str, clave: str | None, puerto: int, usar_ssl: bool, wan: str | None = None):
    preparar()
    prev = fila("SELECT clave FROM iw_router_api WHERE server_id=:i", i=server_id)
    cifrada = _f().encrypt(clave.encode()).decode() if clave else (prev["clave"] if prev else "")
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_router_api (server_id, usuario, clave, puerto, usar_ssl) VALUES (:i, :u, :c, :p, :s) "
                       "ON DUPLICATE KEY UPDATE usuario=:u, clave=:c, puerto=:p, usar_ssl=:s"),
                  {"i": server_id, "u": usuario, "c": cifrada, "p": puerto, "s": 1 if usar_ssl else 0})
        if wan is not None:
            c.execute(text("UPDATE iw_router_api SET wan=:w WHERE server_id=:i"), {"w": wan.strip(), "i": server_id})


def wan_guardada(server_id: int) -> str:
    preparar()
    r = fila("SELECT wan FROM iw_router_api WHERE server_id=:i", i=server_id)
    return (r["wan"] or "") if r else ""


def wan_detectada(api: "Api") -> str:
    """Interface de salida de la ruta por defecto activa (p. ej. 10.254.0.45%sfp-sfpplus1 -> sfp-sfpplus1)."""
    for x in api.leer("/ip/route/print", "=.proplist=dst-address,gateway,immediate-gw,active"):
        if x.get("dst-address") == "0.0.0.0/0" and x.get("active") == "true":
            for g in (x.get("immediate-gw"), x.get("gateway")):
                if g and "%" in g:
                    return g.split("%")[1]
    return ""


def credenciales(server_id: int):
    preparar()
    r = fila("SELECT usuario, clave, puerto, usar_ssl FROM iw_router_api WHERE server_id=:i", i=server_id)
    if not r or not r["clave"]:
        return None
    return {"usuario": r["usuario"], "clave": _f().decrypt(r["clave"].encode()).decode(), "puerto": int(r["puerto"]), "ssl": bool(r["usar_ssl"])}


# ---------------------------------------------------------------- protocolo API de RouterOS
def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    if n < 0x4000:
        return (n | 0x8000).to_bytes(2, "big")
    if n < 0x200000:
        return (n | 0xC00000).to_bytes(3, "big")
    if n < 0x10000000:
        return (n | 0xE0000000).to_bytes(4, "big")
    return b"\xf0" + n.to_bytes(4, "big")


def _decodificar(b: bytes) -> str:
    """RouterOS guarda los textos en Windows-1252 (así los muestra Winbox); algunos vienen en UTF-8."""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("cp1252", "replace")


def _codificar(w: str) -> bytes:
    """Se escribe en Windows-1252 para que Winbox muestre bien las tildes y la Ñ (si no se puede, UTF-8)."""
    try:
        return w.encode("cp1252")
    except UnicodeEncodeError:
        return w.encode("utf-8")


class Api:
    LECTURA = ("/print",)

    def __init__(self, host: str, puerto: int, usuario: str, clave: str, usar_ssl: bool = False, timeout: float = 8):
        s = socket.create_connection((host, puerto), timeout=timeout)
        if usar_ssl:
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            s = ctx.wrap_socket(s)
        self.s = s
        r = self._cmd(["/login", f"=name={usuario}", f"=password={clave}"], validar=False)
        if r and r[0][0] == "!trap":
            raise PermissionError(r[0][1].get("message", "Usuario o contraseña incorrectos"))

    def _rx(self, n):
        b = b""
        while len(b) < n:
            p = self.s.recv(n - len(b))
            if not p:
                raise ConnectionError("El router cerró la conexión")
            b += p
        return b

    def _leer_len(self):
        c = self._rx(1)[0]
        if c < 0x80:
            return c
        if c < 0xC0:
            return ((c & 0x3F) << 8) | self._rx(1)[0]
        if c < 0xE0:
            return ((c & 0x1F) << 16) | int.from_bytes(self._rx(2), "big")
        if c < 0xF0:
            return ((c & 0x0F) << 24) | int.from_bytes(self._rx(3), "big")
        return int.from_bytes(self._rx(4), "big")

    def _cmd(self, palabras, validar=True):
        if validar and not (palabras[0].endswith(self.LECTURA)):
            raise PermissionError("Inventa ISP está en modo solo lectura: comando no permitido")
        enc = [_codificar(w) for w in palabras]
        self.s.sendall(b"".join(_len(len(w)) + w for w in enc) + b"\x00")
        resp = []
        while True:
            frase = []
            while True:
                n = self._leer_len()
                if n == 0:
                    break
                frase.append(_decodificar(self._rx(n)))
            if not frase:
                continue
            tipo, attrs = frase[0], {}
            for w in frase[1:]:
                if w.startswith("="):
                    k, _, v = w[1:].partition("=")
                    attrs[k] = v
            resp.append((tipo, attrs))
            if tipo in ("!done", "!fatal"):
                return resp

    def leer(self, ruta, *args):
        r = self._cmd([ruta, *args])
        for t, a in r:
            if t == "!trap":
                raise RuntimeError(a.get("message", "Error del router"))
        return [a for t, a in r if t == "!re"] + ([r[-1][1]] if r and r[-1][1] and "ret" in r[-1][1] else [])

    RUTAS_PROTEGER = ("/ip/firewall/filter", "/interface/list", "/interface/list/member")

    def escribir_regla(self, accion: str, ruta: str = "/ip/firewall/filter", **campos) -> list:
        """Agregar o quitar reglas del firewall filter y la lista de interfaces de «Proteger» (comentario "InventaWISP: ...").
        Proteger pide confirmación con las líneas a la vista."""
        if ruta not in self.RUTAS_PROTEGER:
            raise PermissionError("Escritura no permitida")
        if accion == "add":
            if not str(campos.get("comment", "")).startswith("InventaWISP:"):
                raise PermissionError("Solo se permite agregar con comentario 'InventaWISP:'")
            palabras = [f"{ruta}/add"] + [f"={k}={v}" for k, v in campos.items()]
        elif accion == "remove":
            palabras = [f"{ruta}/remove", f"=.id={campos['id']}"]
        else:
            raise PermissionError("Escritura no permitida")
        r = self._cmd(palabras, validar=False)
        for t, a in r:
            if t == "!trap":
                raise RuntimeError(a.get("message", "Error del router"))
        return r

    def escribir_usuario(self, accion: str, nombre: str, id: str = "", **campos) -> list:
        """Crear, cambiar o eliminar un usuario del router (/user), solo para «Usuarios de routers». «admin» no se elimina."""
        if accion not in ("add", "set", "remove") or set(campos) - {"name", "group", "password", "address", "disabled"}:
            raise PermissionError("Escritura no permitida")
        if accion == "remove" and nombre.casefold() == "admin":
            raise PermissionError("El usuario admin no se puede eliminar")
        if accion != "add" and not id:
            raise PermissionError("Falta el usuario")
        return self._orden([f"/user/{accion}"] + ([f"=.id={id}"] if id else []) + [f"={k}={v}" for k, v in campos.items()])

    def _orden(self, palabras) -> list:
        """Comando de escritura concreto (respaldo). Lanza RuntimeError si el router responde !trap."""
        r = self._cmd(palabras, validar=False)
        for t, a in r:
            if t == "!trap":
                raise RuntimeError(a.get("message", "Error del router"))
        return r

    def leer_archivo(self, nombre: str, bloque: int = 32768) -> bytes:
        """Descarga un archivo del router por la API (/file/read, RouterOS 7.13+), en bloques y sin alterar los bytes."""
        datos, off = b"", 0
        while True:
            enc = [_codificar(w) for w in ["/file/read", f"=file={nombre}", f"=chunk-size={bloque}", f"=offset={off}"]]
            self.s.sendall(b"".join(_len(len(w)) + w for w in enc) + b"\x00")
            trozo, fin, err = b"", False, ""
            while not fin:
                frase = []
                while True:
                    n = self._leer_len()
                    if n == 0:
                        break
                    frase.append(self._rx(n))
                if not frase:
                    continue
                tipo = frase[0]
                for w in frase[1:]:
                    if w.startswith(b"=data="):
                        trozo += w[6:]
                    elif w.startswith(b"=message="):
                        err = _decodificar(w[9:])
                if tipo == b"!trap":
                    raise RuntimeError(err or "No se pudo leer el archivo")
                fin = tipo in (b"!done", b"!fatal")
            datos += trozo
            off += len(trozo)
            if len(trozo) < bloque:
                return datos

    def respaldo(self, base: str, espera: int = 90) -> dict:
        """Respaldo completo del router: export con contraseñas (.rsc, show-sensitive) y backup binario sin clave
        (dont-encrypt). Se crean, se descargan y se borran del router. Devuelve {'nombre.rsc': bytes, 'nombre.backup': bytes}."""
        import time as _t
        self._orden(["/export", "=show-sensitive=", f"=file={base}"])
        self._orden(["/system/backup/save", f"=name={base}", "=dont-encrypt=yes"])
        out = {}
        for ext in (".rsc", ".backup"):
            nombre, tam_ant = base + ext, -1
            for _ in range(espera):  # espera a que el archivo exista y deje de crecer
                f = [x for x in self.leer("/file/print", f"?name={nombre}", "=.proplist=.id,name,size")]
                tam = int(f[0].get("size") or 0) if f else -1
                if tam > 0 and tam == tam_ant:
                    break
                tam_ant = tam
                _t.sleep(1)
            out[nombre] = self.leer_archivo(nombre)
            for x in self.leer("/file/print", f"?name={nombre}", "=.proplist=.id"):
                self._orden(["/file/remove", f"=.id={x['.id']}"])
        return out

    def cerrar(self):
        try:
            self.s.close()
        except OSError:
            pass


# ---------------------------------------------------------------- routers solo para respaldo (no tienen clientes)
def tabla_respaldo():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_routers_respaldo (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(80) NOT NULL, "
                       "ip VARCHAR(120) NOT NULL, puerto INT NOT NULL DEFAULT 8729, usar_ssl TINYINT NOT NULL DEFAULT 1, usuario VARCHAR(80) NOT NULL, "
                       "clave TEXT NOT NULL, alertas TINYINT NOT NULL DEFAULT 1, activo TINYINT NOT NULL DEFAULT 1, estado VARCHAR(20) NOT NULL DEFAULT '', "
                       "version VARCHAR(60) NOT NULL DEFAULT '', modelo VARCHAR(80) NOT NULL DEFAULT '', notas VARCHAR(255) NOT NULL DEFAULT '', "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))


def guardar_respaldo(rid: int, datos: dict) -> int:
    """Crea o edita un router solo de respaldo. La clave se guarda cifrada; vacía = sin cambios."""
    tabla_respaldo()
    d = dict(datos)
    if d.get("clave"):
        d["clave"] = _f().encrypt(d["clave"].encode()).decode()
    else:
        d.pop("clave", None)
    with engine.begin() as c:
        if rid:
            c.execute(text("UPDATE iw_routers_respaldo SET " + ", ".join(f"{k}=:{k}" for k in d) + " WHERE id=:id"), {**d, "id": rid})
            return rid
        d.setdefault("clave", "")
        return c.execute(text(f"INSERT INTO iw_routers_respaldo ({', '.join(d)}) VALUES ({', '.join(':' + k for k in d)})"), d).lastrowid


def clave_respaldo(rid: int) -> str:
    tabla_respaldo()
    r = fila("SELECT clave FROM iw_routers_respaldo WHERE id=:i", i=rid)
    return _f().decrypt(r["clave"].encode()).decode() if r and r["clave"] else ""


def conectar_respaldo(rid: int) -> Api:
    tabla_respaldo()
    r = fila("SELECT * FROM iw_routers_respaldo WHERE id=:i", i=rid)
    if not r or not r["clave"]:
        raise LookupError("Router de respaldo sin usuario o clave")
    return Api(r["ip"].split(":")[0].strip(), int(r["puerto"]), r["usuario"], _f().decrypt(r["clave"].encode()).decode(), bool(r["usar_ssl"]))


def conectar(server_id: int) -> Api:
    sv = fila("SELECT ip FROM server WHERE id=:i", i=server_id)
    cr = credenciales(server_id)
    if not sv or not cr:
        raise LookupError("Este router no tiene usuario API configurado en Inventa ISP")
    host = (sv["ip"] or "").split(":")[0]
    return Api(host, cr["puerto"], cr["usuario"], cr["clave"], cr["ssl"])


def ip_vista(api: Api, usuario: str) -> str:
    """IP con la que el router ve llegar a Inventa ISP: la de nuestra propia sesión API en /user/active (la más reciente)."""
    s = [x for x in api.leer("/user/active/print") if x.get("name") == usuario and x.get("via", "").startswith("api") and x.get("address")]
    return max(s, key=lambda x: int(x.get(".id", "*0").lstrip("*") or "0", 16))["address"] if s else ""


def resumen(server_id: int) -> dict:
    """Información en vivo del router (solo lectura)."""
    return _resumen(conectar(server_id))


def resumen_respaldo(rid: int) -> dict:
    """Lo mismo que resumen(), para un router solo de respaldo."""
    return _resumen(conectar_respaldo(rid))


def log_respaldo(rid: int) -> list[dict]:
    """Log del propio MikroTik de un router solo de respaldo (/log/print, solo lectura), lo más reciente primero."""
    api = conectar_respaldo(rid)
    try:
        return [{"fecha": x.get("time", ""), "temas": x.get("topics", ""), "mensaje": x.get("message", "")}
                for x in reversed(api.leer("/log/print", "=.proplist=time,topics,message"))]
    finally:
        api.cerrar()


def _resumen(api: Api) -> dict:
    try:
        ident = (api.leer("/system/identity/print") or [{}])[0]
        res = (api.leer("/system/resource/print") or [{}])[0]
        rb = {}
        try:
            rb = (api.leer("/system/routerboard/print") or [{}])[0]
        except RuntimeError:
            pass
        interfaces = [{"nombre": i.get("name", ""), "tipo": i.get("type", ""), "comentario": i.get("comment", ""),
                       "activa": i.get("running") == "true"}
                      for i in api.leer("/interface/print", "=.proplist=name,type,comment,running,disabled")
                      if i.get("disabled") != "true" and i.get("type") not in ("pppoe-in", "l2tp-in", "pptp-in", "sstp-in", "ovpn-in")]
        try:
            wan_auto = wan_detectada(api)
        except RuntimeError:
            wan_auto = ""
        try:
            activos = api.leer("/ppp/active/print", "=count-only=")
            n_ppp = activos[-1].get("ret") if activos and "ret" in activos[-1] else len(activos)
        except RuntimeError:  # router sin el paquete ppp
            n_ppp = ""
        return {"identidad": ident.get("name", ""), "version": res.get("version", ""), "board-name": res.get("board-name", ""),
                "platform": res.get("platform", ""), "uptime": res.get("uptime", ""), "cpu": res.get("cpu", ""),
                "cpu-count": res.get("cpu-count", ""), "cpu-load": (res.get("cpu-load", "") + " %") if res.get("cpu-load") else "",
                "free-memory": _mb(res.get("free-memory")), "total-memory": _mb(res.get("total-memory")),
                "free-hdd-space": _mb(res.get("free-hdd-space")), "serial": rb.get("serial-number", ""), "ppp_activos": n_ppp,
                "interfaces": interfaces, "wan_auto": wan_auto}
    finally:
        api.cerrar()


def _mb(v):
    try:
        return f"{int(v) / 1048576:,.1f} MiB"
    except (TypeError, ValueError):
        return v or ""


def escritura_autorizada(server_id: int) -> bool:
    """Routers donde el administrador autorizó escribir (iw_ajustes 'escritura_routers' = ids separados por coma)."""
    from .db import valor
    v = valor("SELECT valor FROM iw_ajustes WHERE clave='escritura_routers'") or ""
    return str(server_id) in [x.strip() for x in v.split(",")]
