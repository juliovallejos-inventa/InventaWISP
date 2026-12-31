"""ERP › Vendedor, Supervisor y Ventas (jefatura): la venta de campo de prospecto a instalada.

Flujo (cada paso queda en la línea de tiempo de la venta, con quién y cuándo; el estado interno va entre paréntesis):
  Preventa (prospecto)       el vendedor da solo los datos básicos: DNI, nombre, celular, dirección, referencia, zona, paquete
                             que vende y el horario que pide el cliente (mañana, tarde u hora fija). No crea usuario ni nada más.
  Por asignar (preventa)     la oficina la valida y pasa a la bandeja del operador: se crea el pre registro en Clientes ›
                             Instalaciones (tabla «instalaciones» de MikroWISP, PENDIENTE, Vendedor = DNI del vendedor).
  Recursos                   el operador asigna el recurso completo con el flujo de siempre (Aceptar instalación → Nuevo
                             cliente, usuario PPPoE DNI@ftth con clave DNI y el plan vendido ya puestos). La venta guarda el cliente.
  Asignada                   el operador le da técnico y/o cuadrilla, fecha y mañana, tarde u hora fija; aviso al grupo de Telegram.
  En curso / Reprogramada    el técnico salió; o nueva fecha con motivo obligatorio.
  Instalada                  el técnico u oficina confirma que quedó instalado (necesita los recursos asignados).
  Anulada                    con motivo obligatorio; si el pre registro seguía PENDIENTE queda NO INSTALADO.

No cambia ninguna tabla de MikroWISP: lo propio vive en iw_erp_ventas e iw_erp_ventas_log, y lo de MikroWISP
(instalaciones, usuarios) se usa como siempre. Los pre registros que se escriban directo en Instalaciones también
aparecen aquí (se enlazan solos, con el vendedor buscado por su DNI en Personal).

Quién ve qué:
  Vendedor     sus propias ventas (su usuario del sistema está vinculado a su ficha de Personal).
  Supervisor   las de su equipo: las personas que lo tienen como jefe, las de los equipos que lidera, y así hacia abajo.
  Jefatura     todas; también la oficina que valida y asigna.
Permisos: Ajustes › Gestión de personal › ERP › Ventas de campo (llaves crm/campo/*).
"""
import html
import json
import re
import threading
import time
from collections import defaultdict
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud, seguridad
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/erp/campo"
ESTADOS = {"prospecto": ("Preventa", "#8a96a3"), "preventa": ("Por asignar", "#348fe2"), "asignada": ("Asignada", "#727cb6"),
           "en_curso": ("En curso", "#f59c1a"), "reprogramada": ("Reprogramada", "#e6a23c"), "instalada": ("Instalada", "#00acac"),
           "anulada": ("Anulada", "#ff5b57")}
ABIERTOS = ("prospecto", "preventa", "asignada", "en_curso", "reprogramada")
AGENDA = ("asignada", "en_curso", "reprogramada")
TIPOS = {"internet": "Solo internet", "duo": "Dúo (internet + TV)", "portabilidad": "Portabilidad", "migracion": "Migración", "adicional": "Servicio adicional"}
PARA_CLIENTES = ("migracion", "adicional")   # tipos que se venden a quien ya es cliente
VISTAS = {"vendedor": ("Vendedor", "Mis ventas", "/erp/vendedor"), "supervisor": ("Supervisor", "Ventas de mi equipo", "/erp/supervisor"),
          "jefatura": ("Ventas (jefatura)", "Todas las ventas", "/erp/jefatura")}
FRANJAS = {"manana": "Mañana", "tarde": "Tarde", "hora": "Hora fija"}
PESTANAS = [("pendientes", "Preventas por validar", ("prospecto",)), ("preventa", "Bandeja del operador", ("preventa",)),
            ("agenda", "Agenda de instalación", AGENDA), ("instaladas", "Instaladas", ("instalada",)), ("anuladas", "Anuladas", ("anulada",)),
            ("todas", "Todas", tuple(ESTADOS))]
DIAS_TRAER = 45          # pre registros de Instalaciones de los últimos N días que se enlazan solos
_LISTO = False
_ULTIMA_SINC = 0.0


def tablas():
    global _LISTO
    if _LISTO:
        return
    from . import crm, rrhh
    rrhh.tablas()
    crm.tablas()
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_ajustes (clave VARCHAR(60) PRIMARY KEY, valor TEXT NOT NULL)"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_erp_ventas (id INT AUTO_INCREMENT PRIMARY KEY, vendedor_id INT NULL, vendedor_dni VARCHAR(30) NOT NULL DEFAULT '', "
            "dni VARCHAR(20) NOT NULL DEFAULT '', nombre VARCHAR(180) NOT NULL DEFAULT '', celular VARCHAR(40) NOT NULL DEFAULT '', "
            "celular2 VARCHAR(40) NOT NULL DEFAULT '', correo VARCHAR(120) NOT NULL DEFAULT '', direccion VARCHAR(250) NOT NULL DEFAULT '', "
            "referencia VARCHAR(250) NOT NULL DEFAULT '', zona_id INT NOT NULL DEFAULT 0, coordenadas VARCHAR(60) NOT NULL DEFAULT '', "
            "tipo VARCHAR(12) NOT NULL DEFAULT '', perfil_id INT NOT NULL DEFAULT 0, origen VARCHAR(40) NOT NULL DEFAULT 'campo', "
            "estado VARCHAR(14) NOT NULL DEFAULT 'prospecto', motivo VARCHAR(255) NOT NULL DEFAULT '', nota TEXT NULL, "
            "fecha_prog DATETIME NULL, tecnico_id INT NOT NULL DEFAULT 0, cuadrilla_id INT NULL, instalacion_id INT NULL, "
            "cliente_id INT NOT NULL DEFAULT 0, registrado_por INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, "
            "actualizado DATETIME NULL, validado DATETIME NULL, instalado DATETIME NULL, anulado DATETIME NULL, "
            "UNIQUE KEY u_inst (instalacion_id), KEY e (estado), KEY v (vendedor_id), KEY c (creado), KEY d (dni))"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_erp_ventas_log (id INT AUTO_INCREMENT PRIMARY KEY, venta_id INT NOT NULL, "
            "fecha DATETIME DEFAULT CURRENT_TIMESTAMP, operador INT NOT NULL DEFAULT 0, estado VARCHAR(14) NOT NULL DEFAULT '', "
            "texto VARCHAR(500) NOT NULL DEFAULT '', KEY v (venta_id))"))
        # horario que pide el cliente (lo pone el vendedor) y el que se le da al asignar: mañana, tarde u hora fija
        for col in ("pref_franja VARCHAR(6) NOT NULL DEFAULT ''", "pref_hora VARCHAR(5) NOT NULL DEFAULT ''", "prog_franja VARCHAR(6) NOT NULL DEFAULT ''",
                    # lo que paga el cliente al mes (costo de su servicio); si no hay, se usa el precio del plan
                    "precio DECIMAL(10,2) NOT NULL DEFAULT 0",
                    # Julio 23/12: costo de instalación que sale en el contrato (no genera cobro). NULL = venta anterior a este dato: vale 0
                    "costo_instalacion DECIMAL(10,2) NULL"):
            c.execute(text(f"ALTER TABLE iw_erp_ventas ADD COLUMN IF NOT EXISTS {col}"))
    _LISTO = True


# ---------------------------------------------------------------- utilidades
def _pagina(request, nombre, **ctx):
    from .main import pagina
    base = {"ok": request.query_params.get("ok", ""), "error": request.query_params.get("error", "")}
    return pagina(request, nombre, **{**base, **ctx})


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + ((sep + "ok=" + quote(ok)) if ok else (sep + "error=" + quote(error)) if error else ""), status_code=303)


def _op(request) -> int:
    return int(request.state.op["id"])


def _puede(request, permiso: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, "crm/campo/" + permiso)


def _latin(s: str, n: int = 0) -> str:
    """Instalaciones es latin1: se cambian los símbolos que no caben."""
    s = (s or "").translate({0x2192: "->", 0x2013: "-", 0x2014: "-", 0x2026: "...", 0x201c: '"', 0x201d: '"', 0x2018: "'", 0x2019: "'"})
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s[:n] if n else s


def _log(c, vid: int, op: int, estado: str, texto: str):
    c.execute(text("INSERT INTO iw_erp_ventas_log (venta_id, operador, estado, texto) VALUES (:v, :o, :e, :t)"),
              {"v": vid, "o": op, "e": estado, "t": seguridad.marca(texto or "")[:500]})
    if estado and not (texto or "").startswith("Traída"):
        # Alertas ventas (Ajustes): cada cambio de estado va al grupo general de Telegram, después de guardar
        threading.Timer(2.0, alerta_venta, args=(vid, estado, texto or "", op)).start()


def _fecha(s: str, defecto: date) -> date:
    try:
        return date.fromisoformat((s or "")[:10])
    except ValueError:
        return defecto


def _hora_ok(h: str) -> bool:
    try:
        datetime.strptime(h or "", "%H:%M")
        return True
    except ValueError:
        return False


def franja_txt(franja: str, hora: str = "") -> str:
    if franja == "hora":
        return f"Hora fija {hora}" if hora else "Hora fija"
    return FRANJAS.get(franja or "", "")


def yo(request):
    """Ficha de Personal vinculada al usuario que entró al sistema."""
    tablas()
    lid = _op(request)
    p = fila("SELECT id, nombre, dni, rol, grupo_id, jefe_id FROM iw_crm_personal WHERE operador_id=:o AND interno=0", o=lid)
    if p or not lid:
        return p
    # usuario enlazado a su ficha solo desde Gestión personal / accesos (iw_erp_acceso.personal_id o su DNI): se completa el enlace
    try:
        p = fila("SELECT p.id, p.nombre, p.dni, p.rol, p.grupo_id, p.jefe_id FROM iw_erp_acceso a JOIN iw_crm_personal p "
                 "ON (p.id=a.personal_id OR (a.dni<>'' AND p.dni=a.dni)) AND p.interno=0 AND p.operador_id IS NULL "
                 "WHERE a.login_id=:o ORDER BY p.id=a.personal_id DESC LIMIT 1", o=lid)
    except Exception:
        return None
    if p:
        with engine.begin() as c:
            c.execute(text("UPDATE iw_crm_personal SET operador_id=:o WHERE id=:i AND operador_id IS NULL"), {"o": lid, "i": p["id"]})
    return p


def equipo_de(pid: int) -> list[int]:
    """La persona, quienes la tienen como jefe, los integrantes de los equipos que lidera, y así hacia abajo."""
    gente = {int(x["id"]): x for x in filas("SELECT id, jefe_id, grupo_id FROM iw_crm_personal WHERE interno=0")}
    lidera = {}
    for g in filas("SELECT id, lider_id FROM iw_rrhh_grupos WHERE lider_id IS NOT NULL"):
        lidera.setdefault(int(g["lider_id"]), set()).add(int(g["id"]))
    from . import rrhh
    ja = rrhh.jefes_apoyo()
    out, pila = {pid}, [pid]
    while pila:
        p = pila.pop()
        grupos = lidera.get(p, set())
        for q, x in gente.items():
            if q not in out and (int(x["jefe_id"] or 0) == p or p in ja.get(q, ()) or (x["grupo_id"] and int(x["grupo_id"]) in grupos)):
                out.add(q)
                pila.append(q)
    return sorted(out)


def ve_todo(request, p=None) -> bool:
    """Administrador ERP, oficina (valida / asigna) y operadores de MikroWISP sin ficha en Personal ven todas las ventas.
    Un jefe de ventas con ficha ve solo su organización (supervisores y vendedores a su cargo)."""
    from . import acceso
    if acceso.es_libre(request.state.op) or _puede(request, "admin") or _puede(request, "validar") or _puede(request, "asignar"):
        return True
    p = p if p is not None else yo(request)
    return not p or p["rol"] not in ("jefe_ventas", "supervisor", "vendedor")


def _ve_toda_jefatura(request, p) -> bool:
    """Julio 18/12: en la lista de Jefatura solo el Administrador ERP (y operadores sin ficha) ven todas las ventas;
    coordinación, jefes y supervisores con ficha ven las suyas y las de su grupo (validar/asignar siguen en sus bandejas)."""
    from . import acceso
    if acceso.es_libre(request.state.op) or _puede(request, "admin"):
        return True
    return not p or p["rol"] == "admin_erp"


def _alcance(request, vista: str):
    """(condición SQL sobre v., parámetros, aviso) según la vista y quién mira."""
    p = yo(request)
    if vista == "jefatura":
        if _ve_toda_jefatura(request, p):
            return "1=1", {}, ""
        ids = equipo_de(int(p["id"]))
        return f"v.vendedor_id IN ({','.join(str(i) for i in ids)})", {}, ""
    if not p:
        return "1=0", {}, ("Tu usuario del sistema no está vinculado a una ficha de Personal. Pide que lo vinculen en "
                           "ERP › Personal › Rol ERP, equipo y turno › Usuario del sistema.")
    ids = [int(p["id"])] if vista == "vendedor" else equipo_de(int(p["id"]))
    return f"v.vendedor_id IN ({','.join(str(i) for i in ids)})", {}, ""


def _puede_ver(request, v) -> bool:
    if _puede(request, "validar") or _puede(request, "asignar") or (_puede(request, "jefatura") and ve_todo(request)):
        return True
    p = yo(request)
    if not p or not v.get("vendedor_id"):
        return False
    if int(v["vendedor_id"]) == int(p["id"]):
        return True
    return (_puede(request, "supervisor") or _puede(request, "jefatura")) and int(v["vendedor_id"]) in equipo_de(int(p["id"]))


# ---------------------------------------------------------------- enlace con Instalaciones (MikroWISP)
def sincronizar(forzar: bool = False, quien: tuple[int, int] = (0, 0)):
    """Lleva a la venta lo que pasó en Clientes › Instalaciones y enlaza los pre registros nuevos escritos allí.
    quien: (pre registro, operador) cuando se llama justo después de guardarlo, para que el historial lleve el nombre (Julio 29/12)."""
    global _ULTIMA_SINC
    tablas()
    if not forzar and time.time() - _ULTIMA_SINC < 15:
        return
    _ULTIMA_SINC = time.time()
    autor = lambda iid: quien[1] if iid and int(iid) == quien[0] else 0  # noqa: E731
    avisos_inst = []  # (venta, título): asignaciones hechas en Instalaciones también van al grupo de técnicos (Julio 19/12)
    with engine.begin() as c:
        # 1. el operador aceptó el pre registro en Instalaciones: el cliente quedó creado con su PPPoE (recursos asignados).
        #    La venta sigue su curso; queda Instalada cuando el técnico u oficina lo confirma.
        for x in c.execute(text("SELECT v.id, i.userid FROM iw_erp_ventas v JOIN instalaciones i ON i.id=v.instalacion_id "
                                "WHERE i.estate='INSTALADO' AND i.userid>0 AND v.cliente_id=0")).mappings().all():
            ppp = c.execute(text("SELECT pppuser FROM tblservicios WHERE idcliente=:c ORDER BY id LIMIT 1"), {"c": int(x["userid"])}).scalar() or ""
            c.execute(text("UPDATE iw_erp_ventas SET cliente_id=:c, actualizado=NOW() WHERE id=:i"), {"c": int(x["userid"]), "i": x["id"]})
            _log(c, x["id"], 0, "", f"Recursos asignados: cliente Nº {int(x['userid'])}" + (f", usuario PPPoE {ppp}" if ppp else ""))
        # 1b. marcada INSTALADO a mano en Instalaciones (sin crear cliente): no se da por instalada,
        #     solo se anota; la venta queda Instalada cuando el técnico lo confirma.
        for x in c.execute(text("SELECT v.id FROM iw_erp_ventas v JOIN instalaciones i ON i.id=v.instalacion_id "
                                "WHERE i.estate='INSTALADO' AND i.userid=0 AND v.estado IN ('preventa','asignada','en_curso','reprogramada') "
                                "AND NOT EXISTS (SELECT 1 FROM iw_erp_ventas_log g WHERE g.venta_id=v.id AND g.texto LIKE 'Marcada INSTALADO%')")).mappings().all():
            _log(c, x["id"], 0, "", "Marcada INSTALADO en Clientes › Instalaciones: falta que el técnico confirme la instalación")
        # 1c. el operador asignó o cambió técnico / fecha en Instalaciones (Asignar técnico, Fecha y Hora de instalación)
        for x in c.execute(text("SELECT v.id, v.estado, v.tecnico_id, v.fecha_prog, i.id iid, i.idtecnico, i.fecha_instalacion, l.nombre ntec "
                                "FROM iw_erp_ventas v JOIN instalaciones i ON i.id=v.instalacion_id LEFT JOIN login l ON l.id=i.idtecnico "
                                "WHERE i.estate IN ('PENDIENTE','INSTALADO') AND v.estado IN ('preventa','asignada','en_curso','reprogramada')")).mappings().all():
            fi = x["fecha_instalacion"] if isinstance(x["fecha_instalacion"], datetime) and x["fecha_instalacion"].year > 1900 else None
            tec = int(x["idtecnico"] or 0)
            if x["estado"] == "preventa" and tec:
                c.execute(text("UPDATE iw_erp_ventas SET estado='asignada', tecnico_id=:t, fecha_prog=COALESCE(:f, fecha_prog), "
                               "prog_franja=IF(:f IS NULL, prog_franja, 'hora'), actualizado=NOW() WHERE id=:i"), {"t": tec, "f": fi, "i": x["id"]})
                _log(c, x["id"], autor(x["iid"]), "asignada", f"Asignada en Clientes › Instalaciones a {x['ntec'] or 'técnico Nº ' + str(tec)}"
                     + (f" para el {fi:%d/%m/%Y %H:%M}" if fi else ""))
                avisos_inst.append((int(x["id"]), "Instalación asignada"))
            elif x["estado"] != "preventa" and tec and (tec != int(x["tecnico_id"] or 0) or (fi and fi != x["fecha_prog"])):
                c.execute(text("UPDATE iw_erp_ventas SET tecnico_id=:t, fecha_prog=COALESCE(:f, fecha_prog), "
                               "prog_franja=IF(:f IS NULL OR :f=fecha_prog, prog_franja, 'hora'), actualizado=NOW() WHERE id=:i"),
                          {"t": tec, "f": fi, "i": x["id"]})
                _log(c, x["id"], autor(x["iid"]), "", f"Cambiado en Clientes › Instalaciones: técnico {x['ntec'] or tec}" + (f", {fi:%d/%m/%Y %H:%M}" if fi else ""))
                avisos_inst.append((int(x["id"]), "Instalación reasignada" if tec != int(x["tecnico_id"] or 0) else "Instalación reprogramada"))
        # 2. marcada NO INSTALADO allí, o el pre registro fue eliminado → anulada
        for x in c.execute(text("SELECT v.id, i.id iid FROM iw_erp_ventas v LEFT JOIN instalaciones i ON i.id=v.instalacion_id "
                                "WHERE v.instalacion_id IS NOT NULL AND v.estado IN ('preventa','asignada','en_curso','reprogramada') "
                                "AND (i.id IS NULL OR i.estate IN ('NO INSTALADO','RETIRADO'))")).mappings().all():
            motivo = "Pre registro eliminado en Clientes › Instalaciones" if x["iid"] is None else "Marcada NO INSTALADO en Clientes › Instalaciones"
            c.execute(text("UPDATE iw_erp_ventas SET estado='anulada', motivo=:m, anulado=NOW(), actualizado=NOW() WHERE id=:i"), {"m": motivo, "i": x["id"]})
            _log(c, x["id"], autor(x["iid"]), "anulada", motivo)
        # 3. pre registros escritos directo en Instalaciones → aparecen aquí
        #    (solo los posteriores al último reinicio del ERP: ajuste erp_inst_desde_id)
        desde = int(c.execute(text("SELECT valor FROM iw_ajustes WHERE clave='erp_inst_desde_id'")).scalar() or 0)
        nuevos = c.execute(text(
            "SELECT i.id, i.cedula, i.cliente, i.direccion, i.movil, i.telefono, i.email, i.zona, i.Vendedor, i.origen, i.estate, "
            "i.idtecnico, i.fecha_instalacion, i.fecha_ingreso, i.idvendedor, i.userid, i.notas FROM instalaciones i "
            "LEFT JOIN iw_erp_ventas v ON v.instalacion_id=i.id WHERE v.id IS NULL AND i.fecha_ingreso>=:d AND i.id>:desde "
            "AND i.estate IN ('PENDIENTE','INSTALADO','NO INSTALADO')"),
            {"d": date.today() - timedelta(days=DIAS_TRAER), "desde": desde}).mappings().all()
        if nuevos:
            por_dni = {str(x["dni"]).strip(): int(x["id"]) for x in c.execute(text("SELECT id, dni FROM iw_crm_personal WHERE interno=0")).mappings()}
        for i in nuevos:
            fi = i["fecha_instalacion"] if isinstance(i["fecha_instalacion"], datetime) else None
            est = {"INSTALADO": "instalada", "NO INSTALADO": "anulada"}.get(i["estate"]) or ("asignada" if int(i["idtecnico"] or 0) else "preventa")
            vdni = (i["Vendedor"] or "").strip()
            creado = datetime.combine(i["fecha_ingreso"], datetime.min.time()) if isinstance(i["fecha_ingreso"], date) else datetime.now()
            vid = c.execute(text(
                "INSERT INTO iw_erp_ventas (vendedor_id, vendedor_dni, dni, nombre, celular, celular2, correo, direccion, zona_id, origen, estado, "
                "nota, fecha_prog, tecnico_id, instalacion_id, cliente_id, registrado_por, creado, actualizado, validado, instalado, anulado) "
                "VALUES (:vid, :vdni, :dni, :nom, :cel, :cel2, :cor, :dir, :z, :ori, :est, :nota, :fp, :tec, :iid, :cli, :reg, :cr, NOW(), :cr, :ins, :anu)"),
                {"vid": por_dni.get(vdni), "vdni": vdni[:30], "dni": (i["cedula"] or "")[:20], "nom": (i["cliente"] or "")[:180],
                 "cel": (i["movil"] or "")[:40], "cel2": (i["telefono"] or "")[:40], "cor": (i["email"] or "")[:120], "dir": (i["direccion"] or "")[:250],
                 "z": int(i["zona"] or 0), "ori": (i["origen"] or "instalaciones")[:40], "est": est, "nota": i["notas"] or "",
                 "fp": fi if fi and fi.year > 1900 else None, "tec": int(i["idtecnico"] or 0), "iid": int(i["id"]), "cli": int(i["userid"] or 0),
                 "reg": int(i["idvendedor"] or 0), "cr": creado, "ins": (fi if fi and fi.year > 1900 else datetime.now()) if est == "instalada" else None,
                 "anu": datetime.now() if est == "anulada" else None}).lastrowid
            _log(c, vid, int(i["idvendedor"] or 0), est, f"Traída de Clientes › Instalaciones (pre registro Nº {int(i['id'])})")
        # 3b. cuadre con el KPI de clientes, POR SERVICIO (un cliente con 2 servicios = 2 instalaciones).
        #     a) la venta que ya tiene cliente pero no servicio toma el primer servicio libre de ese cliente
        #        (un servicio adicional solo toma uno creado desde el día de la venta, nunca el que el cliente ya tenía; en una
        #        migración el servicio lo elige el coordinador: aquí no se adivina)
        for x in c.execute(text("SELECT v.id, v.cliente_id, v.tipo, v.creado, v.instalacion_id FROM iw_erp_ventas v WHERE v.cliente_id>0 AND v.servicio_id=0 "
                                "AND v.tipo<>'migracion' AND v.estado<>'anulada'")).mappings().all():
            sid = c.execute(text("SELECT MIN(s.id) FROM tblservicios s WHERE s.idcliente=:c AND (:a=0 OR s.instalado>=DATE(:f)) AND NOT EXISTS "
                                 "(SELECT 1 FROM iw_erp_ventas w WHERE w.servicio_id=s.id)"),
                            {"c": int(x["cliente_id"]), "a": int(x["tipo"] == "adicional"), "f": x["creado"]}).scalar()
            if sid:
                c.execute(text("UPDATE iw_erp_ventas SET servicio_id=:s WHERE id=:i"), {"s": int(sid), "i": x["id"]})
                if x["tipo"] == "adicional" and x["instalacion_id"]:  # la oficina lo agregó directo en la ficha: el pre registro queda atendido
                    c.execute(text("UPDATE instalaciones SET estate='INSTALADO', userid=:c, fecha_salida=CURDATE() WHERE id=:i AND estate='PENDIENTE'"),
                              {"c": int(x["cliente_id"]), "i": int(x["instalacion_id"])})
                    _log(c, x["id"], 0, "", f"Recursos asignados: servicio Nº {int(sid)} agregado en la ficha Nº {int(x['cliente_id'])}")
        #     b) todo servicio instalado desde erp_cuadre_desde (por defecto todo el historial) sin venta entra como instalada,
        #        con el vendedor escrito en el cliente (DNI o su equivalencia) y el costo de ESE servicio
        cdesde = c.execute(text("SELECT valor FROM iw_ajustes WHERE clave='erp_cuadre_desde'")).scalar() or "2000-01-01"
        faltan = c.execute(text(
            "SELECT s.id sid, s.costo, s.idperfil, s.instalado, u.id, u.cedula, u.nombre, u.movil, u.telefono, u.correo, u.direccion_principal direccion, u.Vendedor, "
            "(SELECT MAX(i.id) FROM instalaciones i WHERE i.userid=u.id AND NOT EXISTS (SELECT 1 FROM iw_erp_ventas w WHERE w.instalacion_id=i.id)) iid "
            "FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.instalado>=:d AND s.instalado<>'0000-00-00' "
            "AND NOT EXISTS (SELECT 1 FROM iw_erp_ventas v WHERE v.servicio_id=s.id) "
            "AND NOT EXISTS (SELECT 1 FROM iw_erp_ventas v WHERE v.cliente_id=u.id AND v.servicio_id=0) ORDER BY s.id"), {"d": cdesde}).mappings().all()
        if faltan:
            from . import vendedores as _vd
            m_ = _vd.mapa()
            por_dni2 = {str(x["dni"]).strip(): int(x["id"]) for x in c.execute(text("SELECT id, dni FROM iw_crm_personal")).mappings()}
        for u in faltan:
            vdni = _vd.resolver(u["Vendedor"] or "", m_)
            ins = u["instalado"] if isinstance(u["instalado"], datetime) else datetime.combine(u["instalado"], datetime.min.time())
            vid = c.execute(text(
                "INSERT INTO iw_erp_ventas (vendedor_id, vendedor_dni, dni, nombre, celular, celular2, correo, direccion, origen, estado, nota, "
                "instalacion_id, cliente_id, servicio_id, perfil_id, precio, creado, actualizado, validado, instalado) VALUES (:vid, :vdni, :dni, :nom, "
                ":cel, :cel2, :cor, :dir, 'sistema', 'instalada', '', :iid, :cli, :sid, :pf, :pr, :ins, NOW(), :ins, :ins)"),
                {"vid": por_dni2.get(vdni), "vdni": vdni[:30], "dni": (u["cedula"] or "")[:20], "nom": (u["nombre"] or "")[:180],
                 "cel": (u["movil"] or "")[:40], "cel2": (u["telefono"] or "")[:40], "cor": (u["correo"] or "")[:120],
                 "dir": (u["direccion"] or "")[:250], "iid": int(u["iid"]) if u["iid"] else None, "cli": int(u["id"]), "sid": int(u["sid"]),
                 "pf": int(u["idperfil"] or 0), "pr": float(u["costo"] or 0), "ins": ins}).lastrowid
            _log(c, vid, 0, "instalada", f"Traída para cuadrar con el KPI: servicio Nº {int(u['sid'])} del cliente Nº {int(u['id'])}, instalado el {ins:%d/%m/%Y}")
        # 4. ventas con cliente ya creado: lo que paga el cliente (costo de su servicio) para el monto
        #    Julio 21/12: si la venta ya tiene su servicio, se toma ese; si no, nunca para un servicio adicional (el servicio
        #    que ya tiene el cliente es otro y su precio no es el de la venta: salía S/ 35 en un plan de S/ 50)
        c.execute(text("UPDATE iw_erp_ventas v SET v.precio=COALESCE((SELECT s.costo FROM tblservicios s WHERE s.idcliente=v.cliente_id "
                       "AND (v.servicio_id=0 OR s.id=v.servicio_id) ORDER BY s.id DESC LIMIT 1), 0) "
                       "WHERE v.precio=0 AND v.cliente_id>0 AND (v.servicio_id>0 OR v.tipo NOT IN ('adicional','migracion'))"))
        #    y las que no tienen plan toman el de su servicio
        c.execute(text("UPDATE iw_erp_ventas v SET v.perfil_id=COALESCE((SELECT s.idperfil FROM tblservicios s WHERE s.idcliente=v.cliente_id "
                       "AND (v.servicio_id=0 OR s.id=v.servicio_id) ORDER BY s.id DESC LIMIT 1), 0) WHERE v.perfil_id=0 AND v.cliente_id>0 AND (v.servicio_id>0 OR v.tipo NOT IN ('adicional','migracion'))"))
    for vid_, tit in avisos_inst:
        try:
            avisar_telegram(None, _venta(vid_), tit)
        except Exception:  # noqa: BLE001
            pass


_ULTIMA_PPP = 0.0


def instaladas_por_conexion(forzar: bool = False) -> int:
    """Venta en curso cuyo cliente ya está creado y su PPPoE YA CONECTÓ en el router (solo lectura de /ppp/active):
    queda Instalada sola, con la hora de la revisión. Así no depende de que el técnico marque «Instalación terminada»."""
    global _ULTIMA_PPP
    if not forzar and time.time() - _ULTIMA_PPP < 300:
        return 0
    _ULTIMA_PPP = time.time()
    from . import mikrotik as mk
    # la conexión que cuenta es la del servicio DE LA VENTA: en un adicional el servicio anterior ya está conectado, y en una migración
    # también el mismo, así que esa la confirma el técnico o la oficina (Julio 22/12)
    pend = filas("SELECT v.id, v.cliente_id, v.nombre, v.tecnico_id, s.pppuser, s.nodo, s.onu_sn FROM iw_erp_ventas v JOIN tblservicios s ON s.idcliente=v.cliente_id AND (s.id=v.servicio_id "
                 "OR (v.servicio_id=0 AND v.tipo<>'adicional')) WHERE v.tipo<>'migracion' AND v.cliente_id>0 AND v.estado IN ('preventa','asignada','en_curso','reprogramada') AND COALESCE(s.pppuser,'')<>''")
    por_router = defaultdict(list)
    for x in pend:
        por_router[int(x["nodo"] or 0)].append(x)
    n = 0
    for rid, vs in por_router.items():
        try:
            api = mk.conectar(rid)
        except Exception:  # noqa: BLE001
            continue
        try:
            for x in vs:
                try:
                    if api.leer("/ppp/active/print", f"?name={x['pppuser']}"):
                        _paso(int(x["id"]), ABIERTOS, 0, "instalada", f"Instalada: el PPPoE {x['pppuser']} ya está conectado en el router",
                              {"instalado": datetime.now(), "motivo": ""})
                        n += 1
                        # la ONU sale del almacén igual que cuando el técnico confirma (XPON23812A00, 31/12: quedó en su móvil)
                        from . import series_uso
                        series_uso.instalar(x["onu_sn"] or "", "venta", int(x["id"]), int(x["cliente_id"]), x["nombre"] or "", int(x["tecnico_id"] or 0))
                except Exception:  # noqa: BLE001
                    pass
        finally:
            api.cerrar()
    return n


def _ppp_fondo():
    import threading
    if time.time() - _ULTIMA_PPP >= 300:
        threading.Thread(target=instaladas_por_conexion, daemon=True).start()


def reparar_fechas_instalado() -> int:
    """Una vez (1.0.24): ventas traídas de Instalaciones ya instaladas quedaron con la hora de la migración
    como fecha de instalación; se ponen con la fecha real del pre registro."""
    with engine.begin() as c:
        return c.execute(text(
            "UPDATE iw_erp_ventas v JOIN instalaciones i ON i.id=v.instalacion_id "
            "JOIN iw_erp_ventas_log l ON l.venta_id=v.id AND l.estado='instalada' AND l.texto LIKE 'Traída de Clientes%' "
            "SET v.instalado=i.fecha_instalacion WHERE v.estado='instalada' AND i.fecha_instalacion>'1901-01-01' "
            "AND DATE(v.instalado)<>DATE(i.fecha_instalacion)")).rowcount


# ---------------------------------------------------------------- catálogos
def _zonas():
    return filas("SELECT id, zona FROM zonas ORDER BY zona")


def _perfiles():
    return filas("SELECT id, plan, costo FROM perfiles WHERE is_disabled=0 ORDER BY plan")


def tecnicos_erp() -> tuple[list[dict], list[dict]]:
    """Técnicos del ERP (rol técnico o líder de cuadrilla, activos) para asignar instalaciones (Julio, 07/12).
    Devuelve (con usuario: {id=login, nombre, username, personal_id}, sin usuario: {id=personal, nombre, rol})."""
    gente = filas("SELECT p.id, p.nombre, p.rol, COALESCE(l1.id, l2.id) lid, COALESCE(l1.username, l2.username) username "
                  "FROM iw_crm_personal p LEFT JOIN login l1 ON l1.id=p.operador_id AND l1.estado=1 "
                  "LEFT JOIN iw_erp_acceso a ON a.personal_id=p.id AND l1.id IS NULL "
                  "LEFT JOIN login l2 ON l2.id=a.login_id AND l2.estado=1 "
                  "WHERE p.interno=0 AND p.activo=1 AND p.rol IN ('tecnico','lider_cuadrilla') ORDER BY p.nombre")
    con, sin, vistos = [], [], set()
    for g in gente:
        if g["lid"]:
            if int(g["lid"]) not in vistos:
                vistos.add(int(g["lid"]))
                con.append({"id": int(g["lid"]), "nombre": g["nombre"], "username": g["username"], "personal_id": int(g["id"])})
        elif int(g["id"]) not in {x["id"] for x in sin}:
            sin.append({"id": int(g["id"]), "nombre": g["nombre"], "rol": g["rol"]})
    return con, sin


def aviso_sin_acceso(request, sin: list[dict], volver: str) -> str:
    """Aviso con los técnicos sin usuario: botón Crear acceso si quien mira puede crearlo, si no, a quién pedírselo."""
    import html as _h
    from . import acceso as _ac, crm
    if not sin:
        return ""
    op = request.state.op
    puede = _ac.puede_permiso(op, "crm/personal/editar") or _ac.puede_permiso(op, "crm/personal/accesos")
    lis = []
    for g in sin:
        n = _h.escape(g["nombre"])
        bt = ""
        if puede and crm._en_alcance(request, int(g["id"])):
            bt = (f' <button class="btn chico" formaction="/erp/personal/{int(g["id"])}/acceso-equipo" formmethod="post" formnovalidate '
                  f'name="volver_acc" value="{_h.escape(volver)}" onclick="return confirm(\'¿Crear acceso para {n}? '
                  f'Usuario y contraseña inicial: su DNI.\')"><i class="fa-solid fa-user-plus"></i> Crear acceso</button>')
        lis.append(f"<li>{n}{bt}</li>")
    pie = "" if puede else ('<div style="margin-top:6px">Pide al Administrador ERP o al jefe de planta que les cree el acceso en '
                            '<b>ERP › Personal</b>.</div>')
    return ('<div class="aviso" style="margin:0 0 10px"><i class="fa-solid fa-circle-info"></i> Solo se asigna a técnicos del ERP. '
            'Estos técnicos aún <b>no tienen acceso</b> y no se les puede asignar la instalación hasta crearlo:'
            f'<ul style="margin:6px 0 0 18px;display:grid;gap:4px">{"".join(lis)}</ul>{pie}</div>')


def _tecnicos(actual: int = 0):
    """Técnicos del ERP con usuario (login) para asignar; conserva al ya asignado aunque no sea técnico."""
    con = tecnicos_erp()[0]
    if actual and actual not in {x["id"] for x in con}:
        x = fila("SELECT id, nombre, username FROM login WHERE id=:i", i=actual)
        if x:
            con.append({"id": int(x["id"]), "nombre": x["nombre"] + " (no es técnico ERP)", "username": x["username"]})
    return con


def _cuadrillas():
    return filas("SELECT g.id, g.nombre, p.nombre lider FROM iw_rrhh_grupos g LEFT JOIN iw_crm_personal p ON p.id=g.lider_id "
                 "WHERE g.tipo='cuadrilla' AND g.activo=1 ORDER BY g.nombre")


def _vendedores(ids=None):
    w = f" AND id IN ({','.join(str(i) for i in ids) or '0'})" if ids is not None else ""
    return filas(f"SELECT id, nombre, dni, rol FROM iw_crm_personal WHERE interno=0 AND activo=1{w} ORDER BY nombre")


SELECT = ("SELECT v.*, z.zona nzona, pf.plan nplan, COALESCE(NULLIF(v.precio, 0), pf.costo) costo, p.nombre nvendedor, g.nombre nequipo, l.nombre ntecnico, "
          "cu.nombre ncuadrilla FROM iw_erp_ventas v LEFT JOIN zonas z ON z.id=v.zona_id LEFT JOIN perfiles pf ON pf.id=v.perfil_id "
          "LEFT JOIN iw_crm_personal p ON p.id=v.vendedor_id LEFT JOIN iw_rrhh_grupos g ON g.id=p.grupo_id "
          "LEFT JOIN login l ON l.id=v.tecnico_id LEFT JOIN iw_rrhh_grupos cu ON cu.id=v.cuadrilla_id ")


def _cuad(nombre: str) -> str:
    return nombre if nombre.lower().startswith("cuadrilla") else "Cuadrilla " + nombre


def _decorar(x):
    x["estado_txt"], x["estado_color"] = ESTADOS.get(x["estado"], (x["estado"], "#8a96a3"))
    x["tipo_txt"] = TIPOS.get(x["tipo"] or "", "")
    x["ncuadrilla"] = _cuad(x["ncuadrilla"]) if x.get("ncuadrilla") else ""
    x["pref_txt"] = franja_txt(x.get("pref_franja"), x.get("pref_hora"))
    fp = x.get("fecha_prog")
    x["prog_txt"] = "" if not fp else (f"{fp:%d/%m/%Y} " + ({"manana": "mañana", "tarde": "tarde"}.get(x.get("prog_franja") or "") or f"{fp:%H:%M}"))
    return x


# ================================================================ LISTAS
@r.get("/erp/vendedor")
def vista_vendedor(request: Request):
    return _lista(request, "vendedor")


@r.get("/erp/supervisor")
def vista_supervisor(request: Request):
    return _lista(request, "supervisor")


@r.get("/erp/jefatura")
def vista_jefatura(request: Request):
    return _lista(request, "jefatura")


def _lista(request: Request, vista: str):
    sincronizar()
    _ppp_fondo()
    q = request.query_params
    hoy = date.today()
    desde, hasta = _fecha(q.get("desde"), hoy.replace(day=1)), _fecha(q.get("hasta"), hoy)
    pest = q.get("tab") if q.get("tab") in dict((k, 1) for k, _, _ in PESTANAS) else "todas"
    cond_alc, prm, aviso = _alcance(request, vista)
    cond, p = [cond_alc], dict(prm)
    equipo = q.get("equipo", "")
    if vista != "vendedor" and equipo.isdigit():
        cond.append("p.grupo_id=:eq"); p["eq"] = int(equipo)
    vend = q.get("vendedor", "")
    if vista != "vendedor" and vend.isdigit():
        cond.append("v.vendedor_id=:vd"); p["vd"] = int(vend)
    elif vista != "vendedor" and vend == "__sin":
        cond.append("v.vendedor_id IS NULL")
    buscar = (q.get("q") or "").strip()
    if buscar:
        cond.append("(v.dni LIKE :b OR v.nombre LIKE :b OR v.celular LIKE :b OR v.direccion LIKE :b)"); p["b"] = f"%{buscar}%"
    base = " AND ".join(cond)
    # lo abierto se ve siempre; lo cerrado (instaladas, anuladas) según el rango de fechas
    # mes en curso (el rango llega a hoy): lo abierto se ve siempre. Otro mes: lo abierto solo si se registró en ese rango.
    abiertos = "v.estado IN ('" + "','".join(ABIERTOS) + "')"
    rango = (f"({abiertos} OR DATE(COALESCE(v.instalado, v.anulado, v.creado)) BETWEEN :d AND :h)" if desde <= hoy <= hasta else
             f"(DATE(CASE WHEN {abiertos} THEN v.creado ELSE COALESCE(v.instalado, v.anulado, v.creado) END) BETWEEN :d AND :h)")
    p.update(d=desde, h=hasta)
    cuenta = {x["estado"]: int(x["n"]) for x in filas(
        f"SELECT v.estado, COUNT(*) n FROM iw_erp_ventas v LEFT JOIN iw_crm_personal p ON p.id=v.vendedor_id WHERE {base} AND {rango} GROUP BY v.estado", **p)}
    estados = dict((k, e) for k, _, e in PESTANAS)[pest]
    lista = [_decorar(x) for x in filas(
        SELECT + f"WHERE {base} AND {rango} AND v.estado IN ('" + "','".join(estados) + "') "
        + ("ORDER BY v.fecha_prog IS NULL, v.fecha_prog, v.id" if pest == "agenda" else "ORDER BY v.id DESC") + " LIMIT 1000", **p)]
    # ventas del día (y del mes) en el mismo alcance
    pd = {k: v for k, v in p.items() if k not in ("d", "h")}
    dia = fila(f"SELECT SUM(DATE(v.creado)=CURDATE()) registradas, SUM(DATE(v.validado)=CURDATE()) validadas, "
               f"SUM(v.estado IN ('asignada','en_curso','reprogramada') AND DATE(v.fecha_prog)=CURDATE()) agenda_hoy, "
               f"SUM(v.estado='instalada' AND DATE(v.instalado)=CURDATE()) instaladas, SUM(v.estado='anulada' AND DATE(v.anulado)=CURDATE()) anuladas, "
               f"SUM(v.estado='instalada' AND DATE(v.instalado) BETWEEN :md AND :mh) instaladas_mes, "
               f"SUM(IF(v.estado='instalada' AND DATE(v.instalado) BETWEEN :md AND :mh, COALESCE(NULLIF(v.precio, 0), pf.costo, 0), 0)) monto_mes FROM iw_erp_ventas v "
               f"LEFT JOIN perfiles pf ON pf.id=v.perfil_id "
               f"LEFT JOIN iw_crm_personal p ON p.id=v.vendedor_id WHERE {base}", md=desde, mh=hasta, **pd) or {}
    resumen = []
    if vista != "vendedor":
        resumen = filas(f"SELECT p.id, COALESCE(p.nombre, CONCAT('Sin ficha (DNI ', MAX(v.vendedor_dni), ')')) nombre, g.nombre equipo, "
                        f"SUM(v.estado='prospecto') prospectos, SUM(v.estado='preventa') preventa, "
                        f"SUM(v.estado IN ('asignada','en_curso','reprogramada')) agenda, SUM(v.estado='instalada') instaladas, "
                        f"SUM(IF(v.estado='instalada', COALESCE(NULLIF(v.precio, 0), pf.costo, 0), 0)) monto, "
                        f"SUM(v.estado='anulada') anuladas, COUNT(*) total FROM iw_erp_ventas v LEFT JOIN iw_crm_personal p ON p.id=v.vendedor_id "
                        f"LEFT JOIN perfiles pf ON pf.id=v.perfil_id "
                        f"LEFT JOIN iw_rrhh_grupos g ON g.id=p.grupo_id WHERE {base} AND {rango} "
                        f"GROUP BY p.id, CASE WHEN p.id IS NULL THEN v.vendedor_dni END ORDER BY instaladas DESC, total DESC", **p)
    titulo, sub, url = VISTAS[vista]
    ids = None
    if vista == "supervisor":
        me = yo(request)
        ids = equipo_de(int(me["id"])) if me else []
    elif vista == "jefatura":
        me = yo(request)
        if not _ve_toda_jefatura(request, me):
            ids = equipo_de(int(me["id"]))
    filtros = {"desde": desde.isoformat(), "hasta": hasta.isoformat(), "equipo": equipo, "vendedor": vend, "q": buscar}
    qs = lambda **k: urlencode({**{a: b for a, b in filtros.items() if b}, **k})  # noqa: E731
    # navegar por mes (mes anterior / siguiente al de «Desde»)
    ini = desde.replace(day=1)
    ant = (ini - timedelta(days=1)).replace(day=1)
    sig = (ini + timedelta(days=32)).replace(day=1)
    fin = lambda d: (d + timedelta(days=32)).replace(day=1) - timedelta(days=1)  # noqa: E731
    MES = ("", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Setiembre", "Octubre", "Noviembre", "Diciembre")
    nav_mes = {"ant": qs(desde=ant.isoformat(), hasta=fin(ant).isoformat(), tab=pest), "sig": qs(desde=sig.isoformat(), hasta=fin(sig).isoformat(), tab=pest),
               "txt": f"{MES[ini.month]} {ini.year}", "n_ant": MES[ant.month], "n_sig": MES[sig.month]}
    mi_meta = None
    if vista in ("vendedor", "supervisor", "jefatura"):
        from . import metas
        mi_meta = metas.mi_meta(yo(request))
    return _pagina(request, "erp_campo.html", vista=vista, mi_meta=mi_meta, titulo=titulo, sub=sub, url=url, aviso=aviso, lista=lista, dia=dia,
                   resumen=resumen, cuenta=cuenta, pest=pest, pestanas=PESTANAS, filtros=filtros, qs=qs, nav_mes=nav_mes, estados=ESTADOS,
                   equipos=filas("SELECT id, nombre FROM iw_rrhh_grupos WHERE tipo='ventas' AND activo=1 ORDER BY nombre") if vista == "jefatura" else [],
                   vendedores=_vendedores(ids) if vista != "vendedor" else [],
                   puede_nuevo=_puede(request, vista) and (vista != "vendedor" or not aviso),
                   puede_telegram=vista == "jefatura" and _puede(request, "jefatura"), telegram=_tg_conf())


# ================================================================ REGISTRO Y EDICIÓN
def _costo_inst(txt):
    """Costo de instalación escrito en la preventa; vacío = 0."""
    txt = str(txt or "").strip().replace(",", ".")
    if not txt:
        return Decimal(0)
    if not re.fullmatch(r"\d{1,5}(\.\d{1,2})?", txt):
        raise ValueError("Costo de instalación no válido: escribe solo el monto en soles (ej. 50 o 50.00)")
    return Decimal(txt)


def _datos_form(form) -> dict:
    g = lambda k: " ".join((form.get(k) or "").split())  # noqa: E731
    d = {"dni": "".join(ch for ch in g("dni") if ch.isalnum())[:20], "nombre": g("nombre").upper()[:180], "celular": g("celular")[:40],
         "celular2": g("celular2")[:40], "correo": g("correo")[:120], "direccion": g("direccion")[:250], "referencia": g("referencia")[:250],
         "zona_id": int(g("zona_id") or 0) if g("zona_id").isdigit() else 0, "coordenadas": g("coordenadas").replace(" ", "")[:60],
         "tipo": g("tipo") if g("tipo") in TIPOS else "", "perfil_id": int(g("perfil_id")) if g("perfil_id").isdigit() else 0,
         "origen": g("origen")[:40] or "campo", "nota": (form.get("nota") or "").strip()[:2000],
         "pref_franja": g("pref_franja") if g("pref_franja") in FRANJAS else "", "pref_hora": g("pref_hora")[:5],
         "costo_instalacion": _costo_inst(form.get("costo_instalacion"))}
    if d["pref_franja"] == "hora" and not _hora_ok(d["pref_hora"]):
        raise ValueError("Escribe la hora fija que pidió el cliente (ej. 15:30)")
    if d["pref_franja"] != "hora":
        d["pref_hora"] = ""
    if not d["dni"] or not d["nombre"]:
        raise ValueError("DNI y nombre del cliente son obligatorios")
    if not d["celular"]:
        raise ValueError("Falta el celular del cliente")
    if d["coordenadas"]:
        try:
            la, lo = (float(x) for x in d["coordenadas"].split(","))
            if not (-90 <= la <= 90 and -180 <= lo <= 180):
                raise ValueError
        except ValueError:
            raise ValueError("Coordenadas no válidas: escribe latitud,longitud (ej. -6.7714,-79.8409)") from None
    return d


def _recursos(v) -> bool:
    """¿La oficina ya asignó los recursos? En adicional y migración el cliente existe desde antes: cuenta el servicio de la venta."""
    return bool(int((v.get("servicio_id") if v.get("tipo") in PARA_CLIENTES else v.get("cliente_id")) or 0))


def _cliente_del_tipo(d) -> int:
    """Julio 22/12: servicio adicional y migración solo si el documento YA ES cliente; y si ya es cliente, solo esos dos.
    Devuelve la ficha sobre la que se trabajará (0 = cliente nuevo o retirado que vuelve)."""
    from . import ficha_unica
    f = ficha_unica.principal(d["dni"])
    vive = f if f and f["estado"] != "RETIRADO" else None
    if d["tipo"] in PARA_CLIENTES:
        if not vive:
            raise ValueError(f"«{TIPOS[d['tipo']]}» es solo para quien ya es cliente. El documento {d['dni']} " +
                             (f"fue cliente y está retirado (ficha Nº {f['id']}): regístralo como venta normal y se reabrirá su ficha con su historial"
                              if f else "no tiene ficha: revisa el número o elige otro tipo de venta"))
        return int(vive["id"])
    if vive:
        raise ValueError(f"El documento {d['dni']} ya es cliente ({vive['nombre']}, Nº {vive['id']}). Regístralo como Servicio adicional "
                         "(otro servicio o punto) o como Migración (cambio de plan o tecnología)")
    return 0


def _ctx_form(request, v, vid=0):
    me = yo(request)
    puede_elegir = _puede(request, "jefatura") or _puede(request, "validar") or (_puede(request, "supervisor") and me)
    vend = []
    if puede_elegir:
        # Julio 18/12: el jefe de ventas con ficha y el supervisor registran ventas de su gente (también externos sin usuario);
        # la oficina (valida / asigna) elige a cualquiera. Solo personal de ventas, no técnicos ni almacén.
        todo = _puede(request, "validar") or (_puede(request, "jefatura") and ve_todo(request))
        vend = [x for x in _vendedores(None if todo or not me else equipo_de(int(me["id"])))
                if (x["rol"] or "") in ("vendedor", "supervisor", "jefe_ventas", "")]
        if not vid and me and (me.get("rol") or "") == "coordinador":
            vend = []  # Julio 22/12: el coordinador registra la preventa a su propio nombre, sin elegir vendedor
        else:  # el vendedor actual siempre está en la lista: si faltara, el navegador marcaría al primero y cambiaría la venta de dueño
            act = int(v.get("vendedor_id") or 0) if str(v.get("vendedor_id") or "").isdigit() else 0
            if act and act not in {int(x["id"]) for x in vend}:
                vend = [dict(x) for x in filas("SELECT id, nombre, dni, rol FROM iw_crm_personal WHERE id=:i", i=act)] + vend
    return dict(v=v, vid=vid, zonas=_zonas(), perfiles=_perfiles(), tipos=TIPOS, franjas=FRANJAS, vendedores=vend, yo=me)


@r.get(BASE + "/nuevo")
def nuevo(request: Request):
    tablas()
    v = {"origen": "campo", "tipo": "internet", "costo_instalacion": 0}
    me = yo(request)
    if me:
        v["vendedor_id"] = me["id"]
    ctx = _ctx_form(request, v)
    if not me and not ctx["vendedores"]:
        return _ir("/erp/vendedor", error="Tu usuario no está vinculado a una ficha de Personal")
    return _pagina(request, "erp_campo_form.html", titulo="Registrar preventa", volver=request.headers.get("referer") or "/erp/vendedor", **ctx)


@r.post(BASE + "/nuevo")
async def nuevo_guardar(request: Request):
    tablas()
    form = await request.form()
    try:
        d = _datos_form(form)
        ctx = _ctx_form(request, {})
        me = ctx["yo"]
        permitidos = {int(x["id"]) for x in ctx["vendedores"]}
        elegido = int(form.get("vendedor_id")) if str(form.get("vendedor_id") or "").isdigit() else 0
        if elegido and elegido in permitidos:
            d["vendedor_id"] = elegido
        elif me:
            d["vendedor_id"] = int(me["id"])
        else:
            raise ValueError("Elige el vendedor")
        d["vendedor_dni"] = valor("SELECT dni FROM iw_crm_personal WHERE id=:i", i=d["vendedor_id"]) or ""
        abierta = fila("SELECT id, estado FROM iw_erp_ventas WHERE dni=:d AND estado IN ('" + "','".join(ABIERTOS) + "') LIMIT 1", d=d["dni"])
        if abierta:
            raise ValueError(f"El DNI {d['dni']} ya tiene una venta en curso (Nº {abierta['id']}, {ESTADOS[abierta['estado']][0]})")
        d["cliente_id"] = _cliente_del_tipo(d)  # adicional / migración: queda con su ficha; el operador agrega o cambia el servicio allí
        d.update(estado="prospecto", registrado_por=_op(request), actualizado=datetime.now())
        from . import comisiones
        d.update(comisiones.para_venta(d))  # Julio 19/12: la venta guarda la comisión vigente al registrarla
        with engine.begin() as c:
            cols = ", ".join(d)
            vid = c.execute(text(f"INSERT INTO iw_erp_ventas ({cols}) VALUES ({', '.join(':' + k for k in d)})"), d).lastrowid
            _log(c, vid, _op(request), "prospecto", "Preventa registrada por el vendedor"
                 + (f" ({TIPOS[d['tipo']]} para el cliente Nº {d['cliente_id']})" if d.get("cliente_id") else ""))
        if not _faltan(d):  # con los datos completos va directo a la bandeja del operador
            pasar_a_bandeja(vid, _op(request), auto=True)
            return _ir(f"{BASE}/{vid}", ok="Preventa registrada: ya está en la bandeja del operador (Clientes › Instalaciones)")
    except ValueError as e:
        return _pagina(request, "erp_campo_form.html", titulo="Registrar preventa", volver="/erp/vendedor", error=str(e),
                       **_ctx_form(request, {**{k: form.get(k) for k in form.keys()}}))
    return _ir(f"{BASE}/{vid}", ok="Preventa registrada. Para que pase al operador completa: " + ", ".join(_faltan(d)))


def _venta(vid: int):
    x = fila(SELECT + "WHERE v.id=:i", i=vid)
    return _decorar(x) if x else None


def _es_mando(request) -> bool:
    return any(_puede(request, k) for k in ("supervisor", "jefatura", "admin"))


def _de_mi_lado(request, v) -> bool:
    """Su vendedor, o un supervisor / jefe de ventas / admin ERP que la ve (su equipo)."""
    me = yo(request)
    propio = bool(me) and int(v["vendedor_id"] or 0) == int(me["id"])
    return (propio or _es_mando(request)) and _puede_ver(request, v)


def _puede_editar(request, v) -> bool:
    """Julio 17/12: vendedor, supervisor, jefe de ventas y admin ERP corrigen los datos mientras la venta está en curso
    y aún no tiene cliente creado (después se corrige en Clientes)."""
    if v["estado"] in ("instalada", "anulada"):
        return False
    if _puede(request, "validar"):
        return True
    return not _recursos(v) and _de_mi_lado(request, v)


def puede_eliminar_dia(request, v) -> bool:
    """Julio 17/12: el mismo día en que se registró, su vendedor o su mando la pueden eliminar (se equivocó o se canceló),
    mientras no tenga cliente creado. Queda como anulada con el motivo, para que no se pierda el rastro."""
    creado = v["creado"].date() if isinstance(v["creado"], datetime) else None
    return (v["estado"] in ABIERTOS and not _recursos(v) and creado == date.today() and _de_mi_lado(request, v))


@r.get(BASE + "/{vid:int}/contrato")
def contrato(request: Request, vid: int):
    """Julio 18/12: el contrato impreso de Inventa (hojas 1 y 2) ya llenado con los datos de la venta y, si ya se creó,
    del cliente (código, plan y precio). Solo se muestra para imprimir: no guarda nada."""
    from fastapi.responses import HTMLResponse
    from . import contrato_inventa
    from .pdf import como_pdf
    v = _venta(vid)
    if not v or not _puede_ver(request, v):
        return _ir("/erp/vendedor", error="La venta no existe o no es de tu equipo")
    cuerpo = contrato_inventa.documento(int(v["cliente_id"] or 0), v)
    return como_pdf(request, HTMLResponse(f"<html><head><meta charset='utf-8'><title>Contrato venta {vid}</title></head><body>{cuerpo}</body></html>"),
                    f"Contrato - Venta Nº {vid} - {v['nombre'] or ''}")


@r.get(BASE + "/{vid:int}")
def ver(request: Request, vid: int):
    sincronizar()
    v = _venta(vid)
    if not v or not _puede_ver(request, v):
        return _ir("/erp/vendedor", error="La venta no existe o no es de tu equipo")
    log = filas("SELECT g.*, l.nombre nop FROM iw_erp_ventas_log g LEFT JOIN login l ON l.id=g.operador WHERE g.venta_id=:i ORDER BY g.id DESC", i=vid)
    for x in log:
        x["estado_txt"], x["estado_color"] = ESTADOS.get(x["estado"], ("", "#8a96a3"))
    inst = fila("SELECT id, estate, userid, notas FROM instalaciones WHERE id=:i", i=v["instalacion_id"]) if v["instalacion_id"] else None
    if inst:
        inst["obs"] = obs_operador(inst["notas"])
    cliente = fila("SELECT id, nombre, estado FROM usuarios WHERE id=:i", i=v["cliente_id"]) if v["cliente_id"] else None
    recursos = _recursos(v)
    ppp = (valor("SELECT pppuser FROM tblservicios WHERE idcliente=:c ORDER BY id=:s DESC, id LIMIT 1", c=v["cliente_id"], s=int(v["servicio_id"] or 0))
           if cliente and recursos else "")
    from . import ficha_unica
    previa = fila("SELECT id, nombre, estado FROM usuarios WHERE id=:i", i=v["cliente_id"]) if cliente else None
    if v["estado"] in ABIERTOS and not recursos:  # la ficha que ya tiene ese documento: ahí se asignan los recursos
        previa = previa or ficha_unica.principal(v["dni"])
        if previa:
            previa = {**previa, "deuda": ficha_unica.deuda(previa["id"]),
                      "servs": filas("SELECT s.id, s.costo, s.pppuser, COALESCE(p.plan, s.descripcion) plan FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil "
                                     "WHERE s.idcliente=:c ORDER BY s.id LIMIT 12", c=previa["id"])}
    from . import acceso, fotos
    onu_olt = _onu_para_eliminar(v) if v["estado"] == "anulada" and _puede(request, "anular") else None
    return _pagina(request, "erp_campo_ver.html", recursos=recursos, previa=previa, para=v["tipo"] in PARA_CLIENTES, onu_olt=onu_olt, fs=fotos.de("venta", [vid]).get(vid, []), f_cats=fotos.CATEGORIAS,
                   f_subir=fotos.permitido(request, "venta", vid, subir=True), ppp=ppp, titulo=f"Venta Nº {vid}", inst=inst, cliente=cliente, log=log,
                   editar=_puede_editar(request, v), p_validar=_puede(request, "validar"), p_asignar=_puede(request, "asignar"),
                   p_anular=_puede(request, "anular") or puede_eliminar_dia(request, v), p_anular_dia=not _puede(request, "anular") and puede_eliminar_dia(request, v), p_aceptar=acceso.puede_permiso(request.state.op, "clientes/instalaciones/aceptar-instalacion"),
                   tecnicos=_tecnicos(int(v["tecnico_id"] or 0)), tec_sin=aviso_sin_acceso(request, tecnicos_erp()[1], f"{BASE}/{vid}") if _puede(request, "asignar") else "", hoy=date.today().isoformat(), cuadrillas=_cuadrillas(), agenda=AGENDA, tg=bool(_tg_conf()["activo"]),
                   **_ctx_form(request, v, vid))


@r.post(BASE + "/{vid:int}")
async def editar(request: Request, vid: int):
    tablas()
    v = _venta(vid)
    if not v or not _puede_editar(request, v):
        return _ir(f"{BASE}/{vid}", error="Esta venta ya no se puede editar")
    form = await request.form()
    try:
        d = _datos_form(form)
        ctx = _ctx_form(request, v)
        elegido = int(form.get("vendedor_id")) if str(form.get("vendedor_id") or "").isdigit() else 0
        if elegido and elegido in {int(x["id"]) for x in ctx["vendedores"]}:
            d["vendedor_id"] = elegido
            d["vendedor_dni"] = valor("SELECT dni FROM iw_crm_personal WHERE id=:i", i=elegido) or ""
        if not _recursos(v):
            d["cliente_id"] = _cliente_del_tipo(d)
        elif (d["tipo"] != (v["tipo"] or "") and (d["tipo"] in PARA_CLIENTES or v["tipo"] in PARA_CLIENTES)) or (v["tipo"] in PARA_CLIENTES and d["dni"] != v["dni"]):
            raise ValueError("Esta venta ya tiene su servicio asignado: no se puede cambiar el DNI ni el tipo de venta")
        d["actualizado"] = datetime.now()
        if v["estado"] != "instalada":  # si corrigen plan o tipo antes de instalar, se recalcula su comisión
            from . import comisiones
            d.update(comisiones.para_venta(d))
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_ventas SET " + ", ".join(f"{k}=:{k}" for k in d) + " WHERE id=:__i"), {**d, "__i": vid})
            if v["instalacion_id"]:
                _a_instalacion(c, int(v["instalacion_id"]), {**v, **d})
            ci0, ci1 = v["costo_instalacion"] or 0, d["costo_instalacion"]
            _log(c, vid, _op(request), "", "Datos del cliente editados" + (
                f" · Costo de instalación: S/ {ci0:.2f} -> S/ {ci1:.2f}" if ci0 != ci1 else ""))
        if v["estado"] == "prospecto" and not _faltan({**v, **d}):
            pasar_a_bandeja(vid, _op(request), auto=True)
            return _ir(f"{BASE}/{vid}", ok="Datos guardados: ya está en la bandeja del operador")
    except ValueError as e:
        return _ir(f"{BASE}/{vid}", error=str(e))
    return _ir(f"{BASE}/{vid}", ok="Datos guardados")


def _notas_inst(v) -> str:
    partes = [f"Venta ERP Nº {v['id']}"]
    if v.get("tipo"):
        partes.append(TIPOS.get(v["tipo"], v["tipo"]))
    if v.get("cliente_id"):
        partes.append(f"Ya es cliente Nº {v['cliente_id']}: agregar o cambiar el servicio en su ficha, no crear otro cliente")
    if v.get("perfil_id"):
        plan = valor("SELECT plan FROM perfiles WHERE id=:i", i=v["perfil_id"])
        if plan:
            partes.append("Plan " + plan)
    if v.get("pref_franja"):
        partes.append("Prefiere: " + franja_txt(v["pref_franja"], v.get("pref_hora")))
    if v.get("referencia"):
        partes.append("Ref.: " + v["referencia"])
    if v.get("coordenadas"):
        partes.append("Coord.: " + v["coordenadas"])
    if v.get("nota"):
        partes.append(v["nota"])
    return " | ".join(partes).replace("\r", " ").replace("\n", " ")


def obs_operador(notas: str | None) -> str:
    """Lo que el operador escribió en Observaciones del pre registro (todo salvo nuestra primera línea 'Venta ERP Nº ...')."""
    notas = (notas or "").strip()
    if notas.startswith("Venta ERP Nº"):
        notas = notas.split("\n", 1)[1].strip() if "\n" in notas else ""
    return notas


def _a_instalacion(c, iid: int, v):
    """Copia los datos de la venta al pre registro de Instalaciones (solo mientras siga PENDIENTE).
    Las observaciones que el operador agregó debajo de nuestra línea se conservan."""
    previo = obs_operador(c.execute(text("SELECT notas FROM instalaciones WHERE id=:i"), {"i": iid}).scalar())
    notas = _notas_inst(v) + ("\n" + previo if previo else "")
    c.execute(text("UPDATE instalaciones SET cedula=:ced, cliente=:cli, direccion=:dir, movil=:mov, telefono=:tel, email=:em, zona=:z, "
                   "Vendedor=:vend, notas=:notas WHERE id=:i AND estate='PENDIENTE'"),
              {"ced": _latin(v["dni"], 20), "cli": _latin(v["nombre"], 120), "dir": _latin(v["direccion"], 250), "mov": _latin(v["celular"]),
               "tel": _latin(v.get("celular2") or ""), "em": _latin(v.get("correo") or ""), "z": int(v.get("zona_id") or 0),
               "vend": _latin(v.get("vendedor_dni") or ""), "notas": _latin(notas), "i": iid})


# ================================================================ PASOS DEL FLUJO
def _paso(vid: int, desde: tuple, op: int, nuevo: str, texto: str, extra: dict | None = None, inst: dict | None = None):
    """Cambia el estado si la venta está en uno de `desde`; devuelve la venta antes del cambio o lanza ValueError."""
    v = _venta(vid)
    if not v:
        raise ValueError("La venta no existe")
    if v["estado"] not in desde:
        raise ValueError(f"La venta está en «{v['estado_txt']}»: no se puede hacer este paso")
    sets = {"estado": nuevo, "actualizado": datetime.now(), **(extra or {})}
    with engine.begin() as c:
        c.execute(text("UPDATE iw_erp_ventas SET " + ", ".join(f"{k}=:{k}" for k in sets) + " WHERE id=:__i AND estado=:__e"),
                  {**sets, "__i": vid, "__e": v["estado"]})
        if inst and v["instalacion_id"]:
            # técnico y fecha también con el pre registro ya INSTALADO (cliente creado): si no, sincronizar() devolvía la venta
            # al técnico y la fecha anteriores. Lo demás (estado, notas) solo mientras siga PENDIENTE.
            agenda = {k: x for k, x in inst.items() if k in ("idtecnico", "fecha_instalacion")}
            resto = {k: x for k, x in inst.items() if k not in agenda}
            for d, est in ((agenda, "'PENDIENTE','INSTALADO'"), (resto, "'PENDIENTE'")):
                if d:
                    c.execute(text("UPDATE instalaciones SET " + ", ".join(f"{k}=:{k}" for k in d) + f" WHERE id=:__i AND estate IN ({est})"),
                              {**d, "__i": int(v["instalacion_id"])})
        _log(c, vid, op, nuevo, texto)
    return v


def _faltan(v) -> list[str]:
    return [n for k, n in (("direccion", "dirección"), ("zona_id", "zona"), ("tipo", "tipo de venta"), ("perfil_id", "plan")) if not v.get(k)]


def pasar_a_bandeja(vid: int, op: int, auto: bool = False) -> int:
    """Crea el pre registro en Clientes › Instalaciones (bandeja del operador) y la venta queda «Por asignar»."""
    v = _venta(vid)
    if not v:
        raise ValueError("La venta no existe")
    if v["estado"] != "prospecto":
        raise ValueError("Esta preventa ya está en la bandeja del operador")
    faltan = _faltan(v)
    if faltan:
        raise ValueError("Para pasarla al operador completa: " + ", ".join(faltan))
    with engine.begin() as c:
        d = {"cedula": _latin(v["dni"], 20), "cliente": _latin(v["nombre"], 120), "direccion": _latin(v["direccion"], 250),
             "telefono": _latin(v.get("celular2") or ""), "movil": _latin(v["celular"]), "email": _latin(v.get("correo") or ""),
             "Vendedor": _latin(v.get("vendedor_dni") or ""), "Telefonos": "", "origen": _latin(v.get("origen") or "campo"),
             "zona": int(v["zona_id"]), "idtecnico": 0, "estate": "PENDIENTE", "tipo_estrato": 4, "fecha_ingreso": date.today().isoformat(),
             "idnodo": 0, "idvendedor": op, "notas": _latin(_notas_inst(v)), "fecha_instalacion": "0000-00-00 00:00:00"}
        d = crud.completar("instalaciones", d)
        iid = c.execute(text(f"INSERT INTO instalaciones ({', '.join('`' + k + '`' for k in d)}) VALUES ({', '.join(':' + k for k in d)})"), d).lastrowid
        n = c.execute(text("UPDATE iw_erp_ventas SET estado='preventa', instalacion_id=:ii, validado=NOW(), actualizado=NOW() "
                           "WHERE id=:i AND estado='prospecto'"), {"ii": iid, "i": vid}).rowcount
        if not n:
            raise ValueError("Otra persona cambió esta venta: recarga la página")
        _log(c, vid, op, "preventa", ("Datos completos: pasa sola" if auto else "Validada: pasa") +
             f" a la bandeja del operador. Pre registro Nº {iid} en Clientes › Instalaciones")
    crud.log(0, op, f"Nuevo pre registro agregado ({v['nombre']}) desde ERP › Ventas, venta Nº {vid}")
    return iid


@r.post(BASE + "/{vid:int}/validar")
def validar(request: Request, vid: int):
    try:
        pasar_a_bandeja(vid, _op(request))
    except ValueError as e:
        return _ir(f"{BASE}/{vid}", error=str(e))
    return _ir(f"{BASE}/{vid}", ok="Ya está en la bandeja del operador (Clientes › Instalaciones)")


@r.post(BASE + "/{vid:int}/asignar")
async def asignar(request: Request, vid: int):
    form = await request.form()
    try:
        tec = int(form.get("tecnico_id")) if str(form.get("tecnico_id") or "").isdigit() else 0
        cua = int(form.get("cuadrilla_id")) if str(form.get("cuadrilla_id") or "").isdigit() else None
        fp, franja = _programa(form)
        if not tec and not cua:
            raise ValueError("Elige el técnico o la cuadrilla")
        if tec and tec not in {x["id"] for x in _tecnicos(int((_venta(vid) or {}).get("tecnico_id") or 0))}:
            raise ValueError("Elige un técnico del ERP con acceso")
        if cua and not valor("SELECT COUNT(*) FROM iw_rrhh_grupos WHERE id=:i AND tipo='cuadrilla'", i=cua):
            raise ValueError("Cuadrilla no válida")
        quien = ", ".join(x for x in (valor("SELECT nombre FROM login WHERE id=:i", i=tec) if tec else "",
                                      _cuad(valor("SELECT nombre FROM iw_rrhh_grupos WHERE id=:i", i=cua) or "") if cua else "") if x)
        v = _paso(vid, ("preventa", "asignada", "reprogramada"), _op(request), "asignada", f"Asignada a {quien} para el {_cuando(fp, franja)}",
                  {"tecnico_id": tec, "cuadrilla_id": cua, "fecha_prog": fp, "prog_franja": franja, "motivo": ""},
                  {"idtecnico": tec, "fecha_instalacion": fp})
        aviso = avisar_telegram(request, _venta(vid), "Instalación asignada" if v["estado"] == "preventa" else "Instalación reasignada")
    except ValueError as e:
        return _ir(f"{BASE}/{vid}", error=str(e))
    return _ir(f"{BASE}/{vid}", ok="Asignada" + (f". {aviso}" if aviso else ""))


@r.post(BASE + "/{vid:int}/avisar")
def avisar(request: Request, vid: int):
    """Volver a avisar al técnico por el grupo de Telegram, aunque no haya cambiado nada (Julio 29/12)."""
    v = _venta(vid)
    if not v or v["estado"] not in AGENDA or not (v["tecnico_id"] or v["cuadrilla_id"]):
        return _ir(f"{BASE}/{vid}", error="Solo se avisa de una instalación pendiente que ya tiene técnico")
    aviso = avisar_telegram(request, v, "Recordatorio de instalación")
    return _ir(f"{BASE}/{vid}", ok="Se está enviando el aviso al grupo de Telegram: el resultado queda en la línea de tiempo") if aviso else _ir(
        f"{BASE}/{vid}", error="El aviso por Telegram no está configurado (ERP › Ventas (jefatura))")


def _programa(form):
    """Fecha de instalación con mañana, tarde u hora fija (mañana = 08:00 y tarde = 14:00 para el orden de la agenda)."""
    try:
        dia = date.fromisoformat((form.get("fecha") or "")[:10])
    except ValueError:
        raise ValueError("Pon la fecha de instalación") from None
    franja = form.get("franja") if form.get("franja") in FRANJAS else ""
    if not franja:
        raise ValueError("Elige mañana, tarde u hora fija")
    hora = (form.get("hora") or "").strip()[:5]
    if franja == "hora" and not _hora_ok(hora):
        raise ValueError("Escribe la hora fija (ej. 15:30)")
    if dia < date.today():
        raise ValueError("La fecha ya pasó")
    h = {"manana": "08:00", "tarde": "14:00"}.get(franja, hora)
    return datetime.strptime(f"{dia} {h}", "%Y-%m-%d %H:%M"), franja


def _cuando(fp, franja) -> str:
    return f"{fp:%d/%m/%Y} " + ({"manana": "en la mañana", "tarde": "en la tarde"}.get(franja) or f"a las {fp:%H:%M}")


@r.post(BASE + "/{vid:int}/instalada")
def marcar_instalada(request: Request, vid: int):
    try:
        v = _venta(vid)
        if v and not v["cliente_id"] and valor("SELECT estate FROM instalaciones WHERE id=:i", i=v["instalacion_id"] or 0) != "INSTALADO":
            raise ValueError("Primero el operador asigna los recursos (crear cliente con su PPPoE)")
        if v and v["tipo"] in PARA_CLIENTES and not _recursos(v):
            raise ValueError("Primero el operador asigna los recursos: " + ("agregar el servicio" if v["tipo"] == "adicional" else "cambiar el plan") + " en la ficha del cliente")
        _paso(vid, AGENDA, _op(request), "instalada", "Instalación terminada", {"instalado": datetime.now(), "motivo": ""})
    except ValueError as e:
        return _ir(f"{BASE}/{vid}", error=str(e))
    return _ir(f"{BASE}/{vid}", ok="Venta instalada")


@r.post(BASE + "/{vid:int}/iniciar")
def iniciar(request: Request, vid: int):
    try:
        _paso(vid, ("asignada", "reprogramada"), _op(request), "en_curso", "Instalación en curso")
    except ValueError as e:
        return _ir(f"{BASE}/{vid}", error=str(e))
    return _ir(f"{BASE}/{vid}", ok="Marcada en curso")


@r.post(BASE + "/{vid:int}/reprogramar")
async def reprogramar(request: Request, vid: int):
    form = await request.form()
    try:
        motivo = " ".join((form.get("motivo") or "").split())[:255]
        if not motivo:
            raise ValueError("Escribe el motivo de la reprogramación")
        fp, franja = _programa(form)
        _paso(vid, AGENDA, _op(request), "reprogramada", f"Reprogramada al {_cuando(fp, franja)}. Motivo: {motivo}",
              {"fecha_prog": fp, "prog_franja": franja, "motivo": motivo}, {"fecha_instalacion": fp})
        aviso = avisar_telegram(request, _venta(vid), "Instalación reprogramada")
    except ValueError as e:
        return _ir(f"{BASE}/{vid}", error=str(e))
    return _ir(f"{BASE}/{vid}", ok="Reprogramada" + (f". {aviso}" if aviso else ""))


@r.post(BASE + "/{vid:int}/anular")
async def anular(request: Request, vid: int):
    form = await request.form()
    vx = _venta(vid)
    if not vx or not (_puede(request, "anular") or puede_eliminar_dia(request, vx)):
        return _ir(f"{BASE}/{vid}", error="No puedes eliminar esta venta: solo el mismo día en que se registró y antes de crear el cliente")
    try:
        motivo = " ".join((form.get("motivo") or "").split())[:255]
        if not motivo:
            raise ValueError("Escribe el motivo de la anulación")
        v0 = _venta(vid)
        if v0 and v0["estado"] == "instalada":
            # Julio 08/12: la oficina también anula una venta ya instalada (el cliente desistió después del día de la instalación).
            # El pre registro ya está INSTALADO en Instalaciones: solo se le anota; el servicio, el PPPoE y la ONU se retiran aparte.
            _paso(vid, ("instalada",), _op(request), "anulada", f"Anulada después de instalada. Motivo: {motivo}. Falta dar de baja el servicio y el PPPoE",
                  {"motivo": motivo, "anulado": datetime.now()})
            if v0["instalacion_id"]:
                with engine.begin() as c:
                    c.execute(text("UPDATE instalaciones SET notas=CONCAT(COALESCE(notas,''), :n) WHERE id=:i"),
                              {"n": "\n" + _latin(f"Anulada en ERP después de instalada: {motivo}"), "i": int(v0["instalacion_id"])})
            if v0["cliente_id"]:
                crud.log(int(v0["cliente_id"]), _op(request), f"Venta ERP Nº {vid} anulada después de instalada: {motivo}"[:500])
            return _ir(f"{BASE}/{vid}", ok="Venta anulada. Si su ONU sigue en la OLT, elimínala abajo; luego da de baja el servicio y el PPPoE en Clientes")
        _paso(vid, ABIERTOS, _op(request), "anulada", f"Anulada. Motivo: {motivo}", {"motivo": motivo, "anulado": datetime.now()},
              {"estate": "NO INSTALADO", "notas": _latin(f"Anulada en ERP: {motivo}")})
    except ValueError as e:
        return _ir(f"{BASE}/{vid}", error=str(e))
    return _ir(f"{BASE}/{vid}", ok="Venta anulada")


def _onu_para_eliminar(v, forzar: bool = False):
    """ONU del servicio de una venta anulada que sigue autorizada en InventaOLT (para «Eliminar ONU en la OLT»)."""
    from . import olt
    if not v["cliente_id"] or v.get("tipo") == "migracion" or not _recursos(v):  # nunca la ONU del servicio que el cliente ya tenía
        return None
    sv = fila("SELECT id, onu_sn FROM tblservicios WHERE id=:s", s=int(v["servicio_id"] or 0)) if v.get("servicio_id") else None
    sv = sv or fila("SELECT id, onu_sn FROM tblservicios WHERE idcliente=:c AND onu_sn<>'' ORDER BY id LIMIT 1", c=int(v["cliente_id"]))
    sn = "".join(ch for ch in str((sv or {}).get("onu_sn") or "").upper() if ch.isalnum())
    if not sn:
        return None
    try:
        onus = olt.datos(forzar=forzar)["onus"]
    except Exception:  # noqa: BLE001
        return None
    o = next((x for x in onus if (x.get("sn") or "").strip().upper().replace("-", "") == sn), None)
    return {**dict(o), "sn": sn, "servicio_id": int(sv["id"])} if o and o.get("puerto") else None


@r.post(BASE + "/{vid:int}/eliminar-onu")
def eliminar_onu(request: Request, vid: int):
    """Julio 08/12: al anular una venta con la ONU ya autorizada, la oficina la elimina de la OLT con este botón
    (POST /api/v1/onu/eliminar de InventaOLT: «no onu», borra su ficha y no deja respaldo; para volver, autorizar de nuevo)."""
    from . import olt
    v = _venta(vid)
    if not v or v["estado"] != "anulada":
        return _ir(f"{BASE}/{vid}", error="Solo se elimina la ONU de una venta anulada")
    o = _onu_para_eliminar(v, forzar=True)
    if not o:
        return _ir(f"{BASE}/{vid}", error="La ONU de esta venta ya no aparece en InventaOLT")
    lugar = f"{o.get('olt') or ''} {o['puerto']}:{o['onu_id']}".strip()
    try:
        r_ = olt._post("/api/v1/onu/eliminar", {"olt": o["olt_id"], "olt_id": o["olt_id"], "onu": f"{o['puerto']}:{o['onu_id']}",
                                                "puerto": o["puerto"], "onu_id": o["onu_id"], "motivo": "Cliente dio de baja",
                                                "detalle": f"Venta ERP Nº {vid} anulada: {v.get('motivo') or ''}"[:200]})
    except Exception as e:  # noqa: BLE001
        r_ = {"ok": False, "error": str(e)}
    res = str(r_.get("resultado") or "") if isinstance(r_, dict) else ""
    if not isinstance(r_, dict) or r_.get("ok") is False or res == "error" or r_.get("error"):
        err = str((r_ or {}).get("error") or (r_ or {}).get("aviso") or "InventaOLT no eliminó la ONU")
        with engine.begin() as c:
            _log(c, vid, _op(request), "", f"Eliminar ONU {o['sn']} en {lugar} falló: {err}"[:500])
        return _ir(f"{BASE}/{vid}", error=f"No se eliminó: {err}"[:300])
    if res == "simulado":
        return _ir(f"{BASE}/{vid}", error="InventaOLT tiene la escritura desactivada: solo simuló la eliminación")
    txt = f"ONU {o['sn']} eliminada de la OLT ({lugar}) por la oficina"
    try:
        olt.datos(forzar=True)  # refresca la lista guardada para que el botón ya no aparezca
    except Exception:  # noqa: BLE001
        pass
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_onu_vinculo WHERE sn=:s"), {"s": o["sn"]})
        _log(c, vid, _op(request), "", txt)
    if v["cliente_id"]:
        crud.log(int(v["cliente_id"]), _op(request), f"Venta ERP Nº {vid}: {txt}")
    return _ir(f"{BASE}/{vid}", ok=txt + ". Falta dar de baja el servicio y el PPPoE en Clientes.")


# ================================================================ TELEGRAM
def _bot_cloud() -> str:
    """Token del bot ya conectado en Ajustes › Cloud (@inventaISP_bot): se reutiliza si no se pone otro."""
    try:
        from . import respaldo
        return respaldo.conf()["token"]
    except Exception:  # noqa: BLE001
        return ""


def _tg_conf():
    c = crud.ajustes_leer(["iw_erp_tg_token", "iw_erp_tg_chat", "iw_erp_tg_bot"])
    propio = (c["iw_erp_tg_bot"] or ("propio" if c["iw_erp_tg_token"] else "cloud")) == "propio"
    token = c["iw_erp_tg_token"] if propio else _bot_cloud()
    return {"token": token, "propio": propio, "hay_token": bool(c["iw_erp_tg_token"]), "chat": c["iw_erp_tg_chat"], "activo": bool(token and c["iw_erp_tg_chat"])}


def _tg_mandar(token: str, chat: str, texto: str, responder: int = 0) -> tuple[str, int]:
    """(error, message_id). responder: id del mensaje al que se responde."""
    try:
        d = {"chat_id": chat, "text": texto, "parse_mode": "HTML", "disable_web_page_preview": "true"}
        if responder:
            d.update(reply_to_message_id=str(responder), allow_sending_without_reply="true")
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=urllib.parse.urlencode(d).encode(), timeout=8) as resp:
            r_ = json.loads(resp.read().decode() or "{}")
        if r_.get("ok"):
            return "", int((r_.get("result") or {}).get("message_id") or 0)
        return (r_.get("description") or "Telegram no aceptó el mensaje"), 0
    except Exception as e:  # noqa: BLE001
        return str(e)[:200], 0


def _tg_enviar(token: str, chat: str, texto: str) -> str:
    return _tg_mandar(token, chat, texto)[0]


@una_vez
def _tabla_hilos():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_tg_hilos (chat VARCHAR(40) NOT NULL, ref VARCHAR(40) NOT NULL, msg_id BIGINT NOT NULL, "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (chat, ref))"))


def tg_hilo(token: str, chat: str, ref: str, completo: str, corto: str) -> str:
    """Un hilo por caso en cada grupo (Julio 18/12): el primer aviso va completo; los avances siguientes, cortos y como
    respuesta a ese primer mensaje. Si el mensaje inicial ya no existe, Telegram lo manda suelto."""
    _tabla_hilos()
    mid = valor("SELECT msg_id FROM iw_tg_hilos WHERE chat=:c AND ref=:r", c=str(chat), r=ref)
    if mid:
        return _tg_mandar(token, chat, corto, int(mid))[0]
    err, nuevo = _tg_mandar(token, chat, completo)
    print(f"[tg_hilo] {ref} chat={chat} msg={nuevo} err={err[:80]}", flush=True)
    if nuevo:
        with engine.begin() as c:
            c.execute(text("INSERT IGNORE INTO iw_tg_hilos (chat, ref, msg_id) VALUES (:c, :r, :m)"), {"c": str(chat), "r": ref, "m": nuevo})
    return err


def avisar_telegram(request, v, titulo: str) -> str:
    """Manda el aviso al grupo en segundo plano; devuelve un texto para el usuario (vacío si no está configurado)."""
    conf = _tg_conf()
    if not conf["activo"] or not v:
        return ""
    e = html.escape
    zona = v.get("nzona") or ""
    lineas = [f"<b>🛠 {e(titulo)}</b>", f"<b>Cliente:</b> {e(v['nombre'])} (DNI {e(v['dni'])})", f"<b>Celular:</b> {e(v['celular'])}",
              f"<b>Dirección:</b> {e(v['direccion'])}" + (f" · {e(zona)}" if zona else "")]
    if v.get("referencia"):
        lineas.append(f"<b>Referencia:</b> {e(v['referencia'])}")
    if v.get("coordenadas"):
        lineas.append(f"<b>Ubicación:</b> https://maps.google.com/?q={e(v['coordenadas'])}")
    if v.get("fecha_prog"):
        lineas.append(f"<b>Fecha:</b> {e(_cuando(v['fecha_prog'], v.get('prog_franja')))}")
    if v.get("pref_txt"):
        lineas.append(f"<b>Cliente prefiere:</b> {e(v['pref_txt'])}")
    if v.get("cliente_id"):
        ppp = valor("SELECT pppuser FROM tblservicios WHERE idcliente=:c ORDER BY id LIMIT 1", c=v["cliente_id"]) or ""
        lineas.append(f"<b>Cliente Nº:</b> {v['cliente_id']}" + (f" · PPPoE {e(ppp)}" if ppp else ""))
    quien = ", ".join(x for x in (v.get("ntecnico") or "", _cuad(v["ncuadrilla"]) if v.get("ncuadrilla") else "") if x)
    if quien:
        lineas.append(f"<b>Técnico:</b> {e(quien)}")
    venta = " · ".join(x for x in (v.get("tipo_txt") or "", v.get("nplan") or "") if x)
    if venta:
        lineas.append(f"<b>Venta:</b> {e(venta)}")
    if v.get("nvendedor"):
        lineas.append(f"<b>Vendedor:</b> {e(v['nvendedor'])}")
    if v.get("motivo") and v["estado"] == "reprogramada":
        lineas.append(f"<b>Motivo:</b> {e(v['motivo'])}")
    url = str(request.base_url).rstrip("/") if request is not None else "https://sistema.inventa.red"
    lineas.append(f"Venta Nº {v['id']} · {url}{BASE}/{v['id']}")
    vid, op, texto = int(v["id"]), (_op(request) if request is not None else 0), "\n".join(lineas)
    corto = [f"<b>🛠 {e(titulo)}</b>"]
    if quien:
        corto.append(f"<b>Técnico:</b> {e(quien)}")
    if v.get("fecha_prog"):
        corto.append(f"<b>Fecha:</b> {e(_cuando(v['fecha_prog'], v.get('prog_franja')))}")
    if v.get("motivo") and v["estado"] == "reprogramada":
        corto.append(f"<b>Motivo:</b> {e(v['motivo'])}")
    corto = "\n".join(corto)

    def _enviar():
        err = tg_hilo(conf["token"], conf["chat"], f"inst:{vid}", texto, corto)
        with engine.begin() as c:
            _log(c, vid, op, "", "Aviso enviado al grupo de Telegram" if not err else f"No se pudo avisar por Telegram: {err}")
    threading.Thread(target=_enviar, daemon=True).start()
    return "Aviso enviado al grupo de Telegram"


# ---------------------------------------------------------------- Alertas ventas (grupo general)  — Julio 18/12
EVENTOS_VENTA = {"prospecto": "Preventa registrada", "preventa": "Validada (pasa a la bandeja del operador)", "asignada": "Técnico asignado",
                 "reprogramada": "Reprogramada", "en_curso": "Instalación en curso", "instalada": "Instalada", "anulada": "Anulada"}
_EMOJI = {"prospecto": "🆕", "preventa": "✅", "asignada": "👷", "reprogramada": "📅", "en_curso": "🔧", "instalada": "🎉", "anulada": "❌"}


def tgv_conf():
    c = crud.ajustes_leer(["iw_erp_tgv_token", "iw_erp_tgv_chat", "iw_erp_tgv_eventos", "iw_erp_tgv_bot"])
    propio = (c["iw_erp_tgv_bot"] or ("propio" if c["iw_erp_tgv_token"] else "cloud")) == "propio"
    token = c["iw_erp_tgv_token"] if propio else _bot_cloud()
    ev = c["iw_erp_tgv_eventos"]
    eventos = [e for e in ev.split(",") if e in EVENTOS_VENTA] if ev else list(EVENTOS_VENTA)
    return {"token": token, "propio": propio, "hay_token": bool(c["iw_erp_tgv_token"]), "chat": c["iw_erp_tgv_chat"], "eventos": eventos,
            "activo": bool(token and c["iw_erp_tgv_chat"])}


def _chat_cruzado(chat: str, otro: str) -> str:
    """Cada grupo recibe solo lo suyo: no se puede usar el grupo de respaldos (Cloud) ni el de la otra sección."""
    if not chat:
        return ""
    from . import respaldo
    if any(str(g["chat_id"]) == chat and g["respaldos"] for g in respaldo.grupos()):
        return "Ese grupo ya recibe los respaldos de Cloud: elige otro grupo para no mezclar los envíos"
    if chat == otro:
        return "Ese grupo ya se usa en la otra sección: ventas y técnicos deben ir a grupos distintos"
    return ""


def grupo_de_avisos(chat: str) -> str:
    """Al revés de _chat_cruzado: «ventas», «técnicos» o «planta» si ese grupo ya se usa ahí, para no mandarle respaldos."""
    from . import ordenes
    usos = {"ventas": tgv_conf()["chat"], "técnicos": _tg_conf()["chat"], "planta": ordenes.conf_planta()["chat"]}
    return next((k for k, v in usos.items() if v and str(v) == chat), "")


def texto_registro(v: dict, estado: str = "prospecto", quien: str = "") -> str:
    """Ficha de la venta como la mandaban los asesores al grupo (formato de Julio 18/12)."""
    import re
    e = lambda x: html.escape(str(x or ""), quote=False)  # noqa: E731
    ref, fachada = (v.get("referencia") or ""), ""
    m = re.split(r"\s*-?\s*COLOR\s*/\s*TIPO DE FACHADA:\s*", ref, maxsplit=1, flags=re.I)
    if len(m) == 2:
        ref, fachada = m
    mb = re.search(r"(\d+)\s*Mbps", v.get("nplan") or "", re.I)
    obs = " · ".join(x for x in ((v.get("nota") or "").strip(" ()"), ("Prefiere: " + v["pref_txt"]) if v.get("pref_txt") else "") if x)
    asesor = " / ".join(x for x in (v.get("nvendedor") or "", v.get("vendedor_dni") or "") if x)
    tit = "🆕 NUEVA PREVENTA" if estado == "prospecto" else "✅ VENTA VALIDADA · pasa a la bandeja del operador"
    lin = [f"<b>{tit} · Nº {v['id']}</b>", ""]
    if obs:
        lin += [f"<b>OBSERVACIÓN:</b> ({e(obs)})", ""]
    lin += [f"<b>NOMBRE:</b> {e(v.get('nombre'))}", f"<b>DNI:</b> {e(v.get('dni'))}", f"<b>DIRECCIÓN:</b> {e(v.get('direccion'))}"]
    if v.get("nzona"):
        lin.append(f"<b>DISTRITO:</b> {e(v['nzona'])}")
    if ref.strip():
        lin.append(f"<b>REFERENCIA:</b> {e(ref.strip())}")
    if fachada.strip():
        lin.append(f"<b>COLOR / TIPO DE FACHADA:</b> {e(fachada.strip())}")
    lin.append(f"<b>TELÉFONO 1:</b> {e(v.get('celular'))}")
    if v.get("celular2"):
        lin.append(f"<b>TELÉFONO 2:</b> {e(v['celular2'])}")
    if v.get("coordenadas"):
        c_ = (v["coordenadas"] or "").replace(",", ", ")
        lin.append(f"<b>COORDENADAS:</b> {e(c_)} · https://maps.google.com/?q={e(v['coordenadas'])}")
    if v.get("nplan"):
        lin.append(f"<b>PLAN:</b> {mb.group(1) + ' Mbps' if mb else e(v['nplan'])}")
    if v.get("costo"):
        lin.append(f"<b>COSTO REGULAR:</b> S/ {float(v['costo']):.2f}")
    lin += ["", f"<b>ASESOR/DNI:</b> {e(asesor)}"]
    if v.get("tipo_txt"):
        lin += ["", "<b>TIPO DE SERVICIO:</b>", f"✓ {e(v['tipo_txt'])}"]
    if quien:
        lin += ["", f"<i>Registró: {e(quien)}</i>"]
    return "\n".join(lin)


def alerta_venta(vid: int, estado: str, texto: str, op: int):
    try:
        conf = tgv_conf()
        if not conf["activo"] or estado not in conf["eventos"]:
            return
        v = _venta(vid)
        if not v:
            return
        if estado == "prospecto" and v["estado"] != "prospecto":
            return  # se validó sola al registrarse: va un solo mensaje (el de validada)
        quien = (valor("SELECT nombre FROM login WHERE id=:i", i=op) or "") if op else "Sistema"
        e = html.escape
        if estado in ("prospecto", "preventa"):
            err = tg_hilo(conf["token"], conf["chat"], f"venta:{vid}", texto_registro(v, estado, quien),
                          f"<b>{_EMOJI.get(estado, '•')} {e(EVENTOS_VENTA[estado])}</b>\nPor: {e(quien)}")
            if err:
                with engine.begin() as c:
                    c.execute(text("INSERT INTO iw_erp_ventas_log (venta_id, operador, estado, texto) VALUES (:v, 0, '', :t)"),
                              {"v": vid, "t": f"No se pudo enviar la alerta de ventas por Telegram: {err}"[:500]})
            return
        lin = [f"<b>{_EMOJI.get(estado, '•')} Venta Nº {vid} · {e(EVENTOS_VENTA[estado])}</b>",
               f"<b>Cliente:</b> {e(v['nombre'] or '')} (DNI {e(v['dni'] or '')})", f"<b>Celular:</b> {e(v['celular'] or '')}"]
        dire = " · ".join(x for x in (v.get("direccion") or "", v.get("nzona") or "") if x)
        if dire:
            lin.append(f"<b>Dirección:</b> {e(dire)}")
        venta = " · ".join(x for x in (v.get("tipo_txt") or "", v.get("nplan") or "") if x)
        if venta:
            lin.append(f"<b>Plan:</b> {e(venta)}")
        if v.get("nvendedor"):
            lin.append(f"<b>Vendedor:</b> {e(v['nvendedor'])}" + (f" ({e(v['nequipo'])})" if v.get("nequipo") else ""))
        if estado in ("asignada", "reprogramada", "en_curso", "instalada"):
            tec = ", ".join(x for x in (v.get("ntecnico") or "", _cuad(v["ncuadrilla"]) if v.get("ncuadrilla") else "") if x)
            if tec:
                lin.append(f"<b>Técnico:</b> {e(tec)}")
            if v.get("fecha_prog") and estado != "instalada":
                lin.append(f"<b>Fecha:</b> {e(_cuando(v['fecha_prog'], v.get('prog_franja')))}")
        if texto:
            lin.append(f"<i>{e(texto[:300])}</i>")
        lin.append(f"Por: {e(quien)}")
        corto = [f"<b>{_EMOJI.get(estado, '•')} {e(EVENTOS_VENTA[estado])}</b>"]
        if estado in ("asignada", "reprogramada", "en_curso", "instalada"):
            tec = ", ".join(x for x in (v.get("ntecnico") or "", _cuad(v["ncuadrilla"]) if v.get("ncuadrilla") else "") if x)
            if tec:
                corto.append(f"<b>Técnico:</b> {e(tec)}")
            if v.get("fecha_prog") and estado != "instalada":
                corto.append(f"<b>Fecha:</b> {e(_cuando(v['fecha_prog'], v.get('prog_franja')))}")
        if texto:
            corto.append(f"<i>{e(texto[:300])}</i>")
        corto.append(f"Por: {e(quien)}")
        err = tg_hilo(conf["token"], conf["chat"], f"venta:{vid}", "\n".join(lin), "\n".join(corto))
        if err:
            with engine.begin() as c:
                c.execute(text("INSERT INTO iw_erp_ventas_log (venta_id, operador, estado, texto) VALUES (:v, 0, '', :t)"),
                          {"v": vid, "t": f"No se pudo enviar la alerta de ventas por Telegram: {err}"[:500]})
    except Exception:  # noqa: BLE001
        pass


@r.post("/ajustes/alertas-ventas")
async def alertas_ventas_guardar(request: Request):
    form = await request.form()
    volver = "/ajustes/alertas-ventas"
    if form.get("quitar"):
        crud.ajustes_guardar({"iw_erp_tgv_chat": ""})
        return _ir(volver, ok="Alertas de ventas desactivadas")
    token, chat = (form.get("token") or "").strip(), (form.get("chat") or "").strip()
    err = _chat_cruzado(chat, _tg_conf()["chat"])
    if err:
        return _ir(volver, error=err)
    ev = [x for x in form.getlist("eventos") if x in EVENTOS_VENTA]
    modo = "propio" if form.get("bot") == "propio" else "cloud"
    if modo == "propio" and not token and not tgv_conf()["hay_token"]:
        return _ir(volver, error="Escribe el token del otro bot")
    datos = {"iw_erp_tgv_chat": chat, "iw_erp_tgv_eventos": ",".join(ev) or "ninguno", "iw_erp_tgv_bot": modo}
    if token:
        datos["iw_erp_tgv_token"] = token
    crud.ajustes_guardar(datos)
    if form.get("probar"):
        conf = tgv_conf()
        if not conf["activo"]:
            return _ir(volver, error="Falta el token del bot o el ID del grupo")
        err = _tg_enviar(conf["token"], conf["chat"], "✅ Inventa ISP: alertas de ventas conectadas a este grupo. Así se verá cada preventa registrada (ejemplo con la última):")
        if err:
            return _ir(volver, error=f"Telegram respondió: {err}")
        ult = valor("SELECT MAX(id) FROM iw_erp_ventas WHERE estado<>'anulada'")
        v = _venta(int(ult)) if ult else None
        if v:
            _tg_enviar(conf["token"], conf["chat"], "🧪 PRUEBA\n" + texto_registro(v, "prospecto"))
        return _ir(volver, ok="Mensaje de prueba y ejemplo de preventa enviados al grupo de ventas")
    return _ir(volver, ok="Alertas de ventas guardadas")


@r.post("/ajustes/alertas-ventas/detectar")
def alertas_ventas_detectar(request: Request):
    """Grupos donde está el bot (lee sus últimos mensajes). No los agrega a Cloud: así no reciben respaldos."""
    from . import respaldo
    tokens = {t for t in (tgv_conf()["token"], _tg_conf()["token"], _bot_cloud()) if t}
    token = next(iter(tokens), "")
    if not token:
        return _ir("/ajustes/alertas-ventas", error="No hay bot conectado")
    leer = lambda: set(json.loads(crud.ajustes_leer(["iw_erp_tg_vistos"])["iw_erp_tg_vistos"] or "{}"))  # noqa: E731
    antes = leer()
    for t in tokens:
        respaldo.detectar_grupos(t)
    nuevos = leer() - antes
    if not nuevos:
        return _ir("/ajustes/alertas-ventas", error="No encontré grupos nuevos: agrega el bot al grupo, escribe un mensaje ahí (por ejemplo /start) y vuelve a pulsar «Detectar grupos»")
    return _ir("/ajustes/alertas-ventas", ok=f"Grupos detectados: {len(nuevos)}. Elígelo en la lista «Grupo»")


@r.get("/ajustes/alertas-ventas")
def alertas_ventas(request: Request):
    from .main import pagina
    from . import ajustes, respaldo
    cloud = _bot_cloud()
    bot = ajustes._tg_bot(cloud) if cloud else {}
    from . import ordenes as _ord
    return pagina(request, "ajustes_alertas_ventas.html", titulo="Alertas ventas", conf=tgv_conf(), telegram=_tg_conf(), eventos=EVENTOS_VENTA,
                  ev_ordenes=_ord.EVENTOS_ORDEN, ev_ordenes_on=_ord.eventos_orden(), planta=_ord.conf_planta(),
                  bot=bot, hay_cloud=bool(cloud), grupos=_grupos_bot(respaldo))


def _grupos_bot(respaldo) -> list[dict]:
    vistos = json.loads(crud.ajustes_leer(["iw_erp_tg_vistos"])["iw_erp_tg_vistos"] or "{}")
    cloud = {str(g["chat_id"]) for g in respaldo.grupos() if g["respaldos"]}
    out = {k: v for k, v in vistos.items() if k not in cloud}  # el grupo de respaldos no se ofrece
    return [{"chat_id": k, "nombre": v or "Grupo"} for k, v in out.items()]


@r.post("/erp/jefatura/telegram")
async def telegram_guardar(request: Request):
    form = await request.form()
    token, chat = (form.get("token") or "").strip(), (form.get("chat") or "").strip()
    err = "" if form.get("quitar") else _chat_cruzado(chat, tgv_conf()["chat"])
    if err:
        return _ir("/ajustes/alertas-ventas", error=err)
    modo = "propio" if form.get("bot") == "propio" else "cloud"
    if modo == "propio" and not token and not _tg_conf()["hay_token"] and not form.get("quitar"):
        return _ir("/ajustes/alertas-ventas", error="Escribe el token del otro bot")
    from . import ordenes as _ord
    datos = {"iw_erp_tg_chat": chat, "iw_erp_tg_bot": modo,
             "iw_erp_tg_ordenes": ",".join([x for x in form.getlist("ev_ordenes") if x in _ord.EVENTOS_ORDEN]
                                           + ["-" + x for x in _ord.EVENTOS_ORDEN if x not in form.getlist("ev_ordenes")]) or "ninguno"}
    if token:
        datos["iw_erp_tg_token"] = token
    if form.get("quitar"):
        datos = {"iw_erp_tg_chat": ""}
    crud.ajustes_guardar(datos)
    if form.get("probar") and not form.get("quitar"):
        conf = _tg_conf()
        if not conf["activo"]:
            return _ir("/ajustes/alertas-ventas", error="Falta el token del bot o el chat del grupo")
        err = _tg_enviar(conf["token"], conf["chat"], "✅ Inventa ISP: aviso de instalaciones y órdenes de trabajo (averías, mantenimientos…) conectado a este grupo")
        return _ir("/ajustes/alertas-ventas", error=f"Telegram respondió: {err}") if err else _ir("/ajustes/alertas-ventas", ok="Mensaje de prueba enviado al grupo de técnicos")
    return _ir("/ajustes/alertas-ventas", ok="Aviso de instalaciones guardado")


@r.post("/erp/jefatura/telegram-planta")
async def telegram_planta_guardar(request: Request):
    """Grupo de planta (PEXT/PINT): órdenes y tareas de planta externa e interna (Julio 18/12)."""
    from . import ordenes as _ord
    form = await request.form()
    chat = "" if form.get("quitar") else (form.get("chat") or "").strip()
    if chat:
        if not chat.lstrip("-").isdigit():
            return _ir("/ajustes/alertas-ventas", error="El ID del grupo es un número, por ejemplo -1001234567890")
        err = _chat_cruzado(chat, tgv_conf()["chat"]) or ("Ese grupo ya es el de técnicos: elige el grupo de PEXT/PINT" if chat == _tg_conf()["chat"] else "")
        if err:
            return _ir("/ajustes/alertas-ventas", error=err)
    crud.ajustes_guardar({"iw_erp_tgp_chat": chat})
    if form.get("probar") and chat:
        cp = _ord.conf_planta()
        if not cp["activo"]:
            return _ir("/ajustes/alertas-ventas", error="Falta el bot: configura primero el grupo de técnicos o el bot de Cloud")
        err = _tg_enviar(cp["token"], cp["chat"], "✅ Inventa ISP: aviso de labores de planta externa e interna (PEXT/PINT) conectado a este grupo")
        return _ir("/ajustes/alertas-ventas", error=f"Telegram respondió: {err}") if err else _ir("/ajustes/alertas-ventas", ok="Mensaje de prueba enviado al grupo de planta")
    return _ir("/ajustes/alertas-ventas", ok="Grupo de planta quitado" if not chat else "Grupo de planta guardado")


def de_instalacion(iid: int):
    """La venta enlazada a un pre registro de Instalaciones (para completar el Nuevo cliente con usuario DNI@ftth y el plan)."""
    try:
        tablas()
        return fila("SELECT id, perfil_id, coordenadas, tipo, cliente_id, servicio_id, estado FROM iw_erp_ventas WHERE instalacion_id=:i", i=iid)
    except Exception:  # noqa: BLE001
        return None


def agenda_txt(v) -> str:
    """«Nolberto Santiago para el 28/12/2026 en la mañana»."""
    quien = ", ".join(x for x in (v.get("ntecnico") or "", _cuad(v["ncuadrilla"]) if v.get("ncuadrilla") else "") if x) or "sin técnico"
    return quien + (f" para el {_cuando(v['fecha_prog'], v.get('prog_franja'))}" if v.get("fecha_prog") else ", sin fecha")


def tras_editar_instalacion(iid: int, antes: dict, v0: dict | None, etiquetas: dict, op: int) -> str:
    """Después de guardar «Editar Registro» en Clientes › Instalaciones (Julio 29/12): pasa el cambio a la venta en el momento,
    anota en su historial quién guardó y qué cambió, y devuelve el mensaje con lo que de verdad pasó con la asignación."""
    igual = lambda a, b: str(a if a is not None else "").strip().replace("\r\n", "\n") == str(b if b is not None else "").strip().replace("\r\n", "\n")  # noqa: E731
    ahora = fila("SELECT * FROM instalaciones WHERE id=:i", i=iid) or {}
    otros = [n for k, n in etiquetas.items() if k not in ("idtecnico", "fecha_instalacion") and not igual(antes.get(k), ahora.get(k))]
    if not v0 or v0["estado"] not in ("preventa",) + tuple(AGENDA):
        return "Instalación guardada"
    sincronizar(True, (iid, op))
    v = _venta(int(v0["id"]))
    if not v:
        return "Instalación guardada"
    movio = (int(v["tecnico_id"] or 0), v["fecha_prog"]) != (int(v0["tecnico_id"] or 0), v0["fecha_prog"]) or v["estado"] != v0["estado"]
    quito = v["estado"] in AGENDA and int(antes.get("idtecnico") or 0) and not int(ahora.get("idtecnico") or 0)
    cambios = "cambió " + ", ".join(otros) if otros else ""
    if not movio or otros or quito:
        t = "Guardado en Clientes › Instalaciones" + (f": {cambios}" if cambios else "")
        if quito:
            t += f". Se dejó vacío el técnico, pero la venta sigue con {agenda_txt(v)}"
        elif not movio:
            t += (". " if cambios else ": ") + ("Técnico y fecha sin cambios" if v["estado"] in AGENDA else "Sigue sin técnico") \
                + (f" ({agenda_txt(v)})" if v["estado"] in AGENDA else "")
        with engine.begin() as c:
            _log(c, int(v["id"]), op, "", t)
    if v["estado"] == "anulada":
        return "Guardada: la venta quedó anulada"
    if v["estado"] not in AGENDA:
        return "Instalación guardada. Todavía no tiene técnico asignado"
    if quito:
        return f"Guardada, pero la venta sigue con {agenda_txt(v)}. Para cambiarlo elige otro técnico"
    msg = (f"Asignada a {agenda_txt(v)}" if movio else
           ("Datos guardados. Técnico y fecha sin cambios" if otros else "Sin cambios") + f": ya está asignada a {agenda_txt(v)}")
    if v["estado"] != "en_curso" and v["fecha_prog"] and v["fecha_prog"].date() < date.today():
        msg += ". Esa fecha ya pasó: al técnico le sale en «Atrasadas»"
    return msg


def vincular_servicio(vt: dict, iid: int, cid: int, sid: int, op: int):
    """La oficina asignó los recursos sobre la ficha que ya existía: el pre registro queda atendido y la venta con ese servicio."""
    with engine.begin() as c:
        c.execute(text("UPDATE instalaciones SET estate='INSTALADO', userid=:c, fecha_salida=CURDATE() WHERE id=:i AND estate='PENDIENTE'"), {"c": cid, "i": iid})
        if not vt.get("venta_id"):
            return
        s = c.execute(text("SELECT pppuser, costo FROM tblservicios WHERE id=:s"), {"s": sid}).mappings().first() or {}
        c.execute(text("UPDATE iw_erp_ventas SET cliente_id=:c, servicio_id=:s, precio=:p, actualizado=NOW() WHERE id=:i AND servicio_id=0"),
                  {"c": cid, "s": sid, "p": s.get("costo") or 0, "i": vt["venta_id"]})
        _log(c, vt["venta_id"], op, "", f"Recursos asignados en la ficha Nº {cid}: " + ("plan cambiado en el" if vt["tipo"] == "migracion" else "agregado el")
             + f" servicio Nº {sid}, usuario PPPoE {s.get('pppuser') or '-'}")


@r.post(BASE + "/dni")
async def consultar_dni(request: Request):
    """RENIEC con el mismo validador de Clientes; avisa si ya es cliente o ya tiene una venta en curso."""
    from fastapi.responses import JSONResponse
    from . import docid
    tablas()
    f = await request.form()
    dni = "".join(ch for ch in (f.get("dni") or "") if ch.isdigit())
    vid = int(f.get("id") or 0) if str(f.get("id") or "").isdigit() else 0
    res = {} if f.get("solo") else await run_in_threadpool(docid.consultar, dni)  # solo=1: nada más si es cliente (no gasta consulta de RENIEC)
    from . import ficha_unica
    cli = ficha_unica.principal(f.get("dni"))
    if cli:
        res["retirado" if cli["estado"] == "RETIRADO" else "cliente"] = {"id": int(cli["id"]), "nombre": cli["nombre"], "estado": cli["estado"]}
    abierta = fila("SELECT id, estado FROM iw_erp_ventas WHERE dni=:d AND id<>:i AND estado IN ('" + "','".join(ABIERTOS) + "') LIMIT 1", d=dni, i=vid)
    if abierta:
        res["venta"] = {"id": int(abierta["id"]), "estado": ESTADOS[abierta["estado"]][0]}
    return JSONResponse(res)
