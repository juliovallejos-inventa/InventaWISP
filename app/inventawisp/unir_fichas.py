"""Ajustes › Unir fichas repetidas (Julio 22/12/2026, solo administradores).

El cliente que se retiró y volvió tiene hoy varias fichas con el mismo DNI / RUC. Aquí se unen en la vigente:
  - facturas, pagos, comprobantes, saldos, tickets, órdenes, recojos, mensajes y log pasan a la ficha que queda;
  - la ficha vieja sale de `usuarios` (el cliente se ve UNA sola vez en todo el sistema) y se guarda entera en iw_fichas_archivo;
    un enlace viejo lleva a la vigente;
  - su deuda queda en estado «anterior»: no cuenta para el corte, los recordatorios ni el archivo del BCP hasta que se decida cobrarla;
  - cada fila movida queda anotada en iw_fichas_mov, así que la unión se puede deshacer.
Solo se mueven filas de la base: no toca routers ni OLT, no envía nada a SUNAT ni avisa al cliente."""
import json
import re
from datetime import date, datetime
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud, ficha_unica
from .db import engine, fila, filas, una_vez, valor

r = APIRouter()
BASE = "/ajustes/unir-fichas"
DESDE = datetime(2026, 12, 24, 4, 0)  # no antes de revisar la primera facturación automática (24/12 03:30)

# tabla → columna con el número de cliente: pasan a la ficha que queda
MOVER = {"facturas": "idcliente", "factura_electronica_peru": "idcliente", "operaciones": "idcliente", "saldos": "iduser", "logsistema": "idcliente",
         "soporte": "idcliente", "tareas": "cliente", "notas": "idcliente", "contratos": "idcliente", "notacredito": "cliente", "credito": "idcliente",
         "reporte": "idcliente", "iw_promesas": "idcliente", "instalaciones": "userid", "iw_erp_ventas": "cliente_id", "iw_erp_ordenes": "cliente_id",
         "iw_recojo_items": "cliente_id", "iw_crm_vendedor_cambios": "cliente_id", "iw_comisiones": "cliente_id", "almacen": "userid",
         "iw_alm_movs": "cliente_id", "iw_alm_series": "cliente_id", "mail": "userid", "smsmensajes": "user", "smsinbox": "cliente",
         "noticenter": "cliente", "iw_msg_envios": "cliente", "whatsapp": "idcliente", "mensajeria": "idcliente", "push": "cliente",
         "iw_onu_vinculo": "idcliente"}
NOMBRES = {"facturas": "Facturas", "factura_electronica_peru": "Comprobantes SUNAT", "operaciones": "Pagos", "saldos": "Saldos", "logsistema": "Registros del log",
           "soporte": "Tickets", "instalaciones": "Instalaciones", "iw_erp_ventas": "Ventas", "iw_erp_ordenes": "Órdenes", "iw_recojo_items": "Equipos de recojo",
           "mail": "Correos", "smsmensajes": "Mensajes", "noticenter": "Avisos", "contratos": "Contratos", "notas": "Notas y documentos",
           "iw_crm_vendedor_cambios": "Cambios de vendedor", "smsinbox": "SMS recibidos", "iw_msg_envios": "Mensajes masivos", "tareas": "Tareas",
           "iw_onu_vinculo": "ONU vinculadas", "iw_promesas": "Promesas de pago", "iw_comisiones": "Comisiones", "notacredito": "Notas de crédito",
           "almacen": "Equipos", "iw_alm_movs": "Movimientos de almacén", "iw_alm_series": "Series de almacén", "reporte": "Reportes de pago"}
# una sola fila por cliente: la vieja se guarda en el archivo y se quita
ARCHIVAR = {"tblavisouser": "cliente", "iw_recojo_seg": "cliente_id", "iw_cliente_cargos": "cliente"}
# historial técnico que no se muestra por ficha
IGNORAR = {"radacct", "iw_import_clientes_filas", "iw_mk_simulacion", "tmpfactura", "tmptl", "electronicatmp", "afiptmp", "smartolt_queues",
           "iw_fichas_archivo", "iw_fichas_mov", "iw_fichas_union"}


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_fichas_union (id INT AUTO_INCREMENT PRIMARY KEY, ficha INT NOT NULL, nombre VARCHAR(200) NOT NULL DEFAULT '', "
                       "viejas VARCHAR(120) NOT NULL, op INT NOT NULL DEFAULT 0, fecha DATETIME NOT NULL, deshecha DATETIME NULL, deshecha_op INT NOT NULL DEFAULT 0, "
                       "KEY (ficha)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_fichas_archivo (ficha_vieja INT PRIMARY KEY, union_id INT NOT NULL, ficha INT NOT NULL, etapa LONGTEXT NOT NULL, "
                       "datos LONGTEXT NOT NULL, KEY (ficha), KEY (union_id)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_fichas_mov (id BIGINT AUTO_INCREMENT PRIMARY KEY, union_id INT NOT NULL, tabla VARCHAR(64) NOT NULL, "
                       "fila VARCHAR(64) NOT NULL, de INT NOT NULL, KEY (union_id, tabla)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"))


def _existentes() -> dict:
    """{tabla: clave primaria} de las tablas de MOVER que hay en esta base."""
    pk = {}
    for x in filas("SELECT TABLE_NAME t, COLUMN_NAME c FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND COLUMN_KEY='PRI'"):
        pk.setdefault(x["t"], []).append(x["c"])
    cols = {(x["t"], x["c"]) for x in filas("SELECT TABLE_NAME t, COLUMN_NAME c FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()")}
    return {t: pk[t][0] for t, col in MOVER.items() if (t, col) in cols and len(pk.get(t, [])) == 1}


def _fijas() -> dict:
    """{tabla: SQL} con las fechas que MariaDB cambiaría sola al actualizar la fila (ON UPDATE): se escriben con su mismo valor."""
    out = {}
    for x in filas("SELECT TABLE_NAME t, COLUMN_NAME c FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND EXTRA LIKE '%on update%'"):
        out[x["t"]] = out.get(x["t"], "") + f", `{x['c']}`=`{x['c']}`"
    return out


def _no_previstas(viejas: list[int], pks: dict) -> list[str]:
    """Tablas con datos de la ficha vieja que esta herramienta no sabe mover: si hay alguna, no se une."""
    marcas = ",".join(str(int(i)) for i in viejas)
    out = []
    for x in filas("SELECT c.TABLE_NAME t, c.COLUMN_NAME c FROM information_schema.COLUMNS c JOIN information_schema.TABLES b ON b.TABLE_SCHEMA=c.TABLE_SCHEMA "
                   "AND b.TABLE_NAME=c.TABLE_NAME WHERE c.TABLE_SCHEMA=DATABASE() AND b.TABLE_TYPE='BASE TABLE' AND c.DATA_TYPE LIKE '%int%' "
                   "AND (c.COLUMN_NAME IN ('idcliente','cliente','cliente_id','iduser','userid','user','id_cliente'))"):
        if x["t"] in IGNORAR or x["t"] in ARCHIVAR or x["t"] == "usuarios" or (x["t"] in pks and MOVER[x["t"]] == x["c"]):
            continue
        if valor(f"SELECT 1 FROM `{x['t']}` WHERE `{x['c']}` IN ({marcas}) LIMIT 1"):
            out.append(x["t"])
    return out


def _f(v) -> str:
    s = str(v or "")[:10]
    return "" if s < "1971" else s


def _etapa(cid: int, hasta_hoy: bool = False) -> dict:
    """Un período del cliente, leído de su log y de lo que guardó al retirarse: alta, plan, suspensiones y retiro."""
    a = fila("SELECT fecha_registro, fecha_retirado, data_retirado FROM tblavisouser WHERE cliente=:c", c=cid) or {}
    # si ya se le unieron fichas, lo que vino de ellas pertenece a sus propios períodos
    aj = {(x["tabla"], str(x["fila"])) for x in filas("SELECT m.tabla, m.fila FROM iw_fichas_mov m JOIN iw_fichas_union u ON u.id=m.union_id "
                                                      "WHERE u.ficha=:c AND m.tabla IN ('logsistema','facturas')", c=cid)}
    ev = filas("SELECT id, fechalog, log FROM logsistema WHERE idcliente=:c AND (log LIKE 'Nuevo cliente%' OR log LIKE '%Suspendido%' OR log LIKE '%Activado%' "
               "OR log LIKE 'Cliente Retirado%' OR log LIKE 'Cliente reactivado%') ORDER BY fechalog, id", c=cid)
    ev = [x for x in ev if ("logsistema", str(x["id"])) not in aj]
    d = str(a.get("data_retirado") or "")
    ins = sorted(x for x in re.findall(r's:9:"instalado";s:10:"(\d{4}-\d\d-\d\d)"', d) if x > "1971")
    fs = [x for x in filas("SELECT id, emitido, estado FROM facturas WHERE idcliente=:c", c=cid) if ("facturas", str(x["id"])) not in aj]
    fact = {"a": min((_f(x["emitido"]) for x in fs if _f(x["emitido"])), default=""), "n": len(fs), "p": sum(x["estado"] == "pagado" for x in fs)}
    altas = [_f(x["fechalog"]) for x in ev if x["log"].startswith("Nuevo cliente")]
    planes = [x["p"] for x in filas("SELECT COALESCE(p.plan, s.descripcion) p FROM tblservicios s LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:c", c=cid)]
    if not planes:
        planes = [" ".join(x.split()) for x in re.findall(r's:11:"descripcion";s:\d+:"(.*?)";s:5:"costo"', d, re.S)]
    pasos = [{"f": str(x["fechalog"])[:16], "t": "Suspendido" if "uspendido" in x["log"] else "Reabierto" if "reactivado" in x["log"] else "Retirado" if "Retirado" in x["log"] else "Activado"}
             for x in ev if not x["log"].startswith("Nuevo cliente")]
    return {"ficha": cid, "alta": (altas or [None])[0] or min([x for x in ([_f(fact.get("a"))] + ins[:1]) if x] or [_f(a.get("fecha_registro"))]),
            "retiro": "" if hasta_hoy else _f(a.get("fecha_retirado")), "planes": planes, "pasos": pasos, "facturas": int(fact.get("n") or 0), "pagadas": int(fact.get("p") or 0),
            "suspensiones": sum(1 for x in pasos if x["t"] == "Suspendido")}


def historia(cid: int) -> dict | None:
    """Para la ficha del cliente: sus períodos anteriores (de las fichas unidas) y su deuda anterior. None si nunca se unió nada."""
    tablas()
    ar = filas("SELECT ficha_vieja, etapa FROM iw_fichas_archivo WHERE ficha=:c", c=cid)
    deuda = fila("SELECT COUNT(*) n, COALESCE(SUM(total),0) t FROM facturas WHERE idcliente=:c AND estado='anterior'", c=cid) or {}
    if not ar and not int(deuda.get("n") or 0):
        return None
    et = sorted((json.loads(x["etapa"]) for x in ar), key=lambda e: e["alta"] or "")
    return {"etapas": et, "fichas": [e["ficha"] for e in et], "deuda_n": int(deuda.get("n") or 0), "deuda": deuda.get("t") or 0}


def destino(cid: int) -> int:
    """Ficha donde quedó una ficha unida (0 si ese número no es de una ficha archivada)."""
    tablas()
    return int(valor("SELECT ficha FROM iw_fichas_archivo WHERE ficha_vieja=:c", c=int(cid)) or 0)


def grupos() -> list[dict]:
    """Documentos con más de una ficha; en cada uno, la que quedaría y por qué no se puede unir (si es el caso)."""
    por = {}
    for u in filas("SELECT u.id, u.nombre, u.cedula, u.estado, a.fecha_retirado, (SELECT COUNT(*) FROM tblservicios s WHERE s.idcliente=u.id) servicios "
                   "FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id ORDER BY u.id"):
        if ficha_unica.es_doc(u["cedula"]):
            por.setdefault(ficha_unica.limpio(u["cedula"]), []).append({**u, "id": int(u["id"]), "retiro": _f(u["fecha_retirado"])})
    out = []
    for doc, fs in por.items():
        if len(fs) < 2:
            continue
        fs.sort(key=lambda u: (u["estado"] == "RETIRADO", u["estado"] == "SUSPENDIDO", -u["id"]))
        vivas = [u for u in fs if u["estado"] != "RETIRADO"]
        con_serv = [u for u in fs[1:] if int(u["servicios"] or 0)]
        motivo = (f"Tiene {len(vivas)} fichas sin retirar: primero decide cuál queda y ordena sus servicios" if len(vivas) > 1 else
                  f"La ficha Nº {con_serv[0]['id']} todavía tiene un servicio" if con_serv else "")
        out.append({"doc": doc, "queda": fs[0], "viejas": fs[1:], "motivo": motivo})
    return sorted(out, key=lambda g: (bool(g["motivo"]), g["queda"]["nombre"] or ""))


def grupo(cid: int) -> dict:
    g = next((x for x in grupos() if x["queda"]["id"] == int(cid)), None)
    if not g:
        raise ValueError("Ese cliente ya no tiene fichas repetidas")
    return g


def previa(cid: int) -> dict:
    """Lo que pasaría al unir. Solo lee."""
    tablas()
    g = grupo(cid)
    v = [u["id"] for u in g["viejas"]]
    marcas = ",".join(map(str, v))
    pks = _existentes()
    cuenta = [(NOMBRES.get(t, t), int(valor(f"SELECT COUNT(*) FROM `{t}` WHERE `{MOVER[t]}` IN ({marcas})") or 0)) for t in pks]
    deuda = filas(f"SELECT id, idcliente, emitido, vencimiento, total FROM facturas WHERE idcliente IN ({marcas}) AND estado='No pagado' ORDER BY id")
    saldo = valor(f"SELECT COALESCE(SUM(monto),0) FROM saldos WHERE iduser IN ({marcas}) AND estado='no cobrado'") or 0
    motivos = [g["motivo"]] if g["motivo"] else []
    raras = _no_previstas(v, pks)
    if raras:
        motivos.append("Hay datos que esta herramienta no sabe mover: " + ", ".join(raras))
    futura = valor(f"SELECT id FROM facturas WHERE idcliente IN ({marcas}) AND tipo=2 AND estado<>'anulado' AND vencimiento>CURDATE() LIMIT 1")
    if futura:
        motivos.append(f"La factura Nº {futura} de la ficha anterior todavía no vence: si se une ahora, el sistema creería que el próximo mes ya está facturado")
    etapas = sorted([_etapa(i) for i in v] + [_etapa(cid, g["queda"]["estado"] != "RETIRADO")], key=lambda e: e["alta"] or "")
    return {**g, "cuenta": [x for x in cuenta if x[1]], "deuda": deuda, "deuda_t": sum((x["total"] for x in deuda), 0), "saldo": saldo, "motivos": motivos, "etapas": etapas, "pks": pks}


def _json(f) -> dict:
    """La fila completa en JSON, sin perder nada: los campos binarios van en hexadecimal."""
    return {k: (x if x is None or isinstance(x, (int, float)) else {"hex": bytes(x).hex()} if isinstance(x, (bytes, bytearray)) else str(x)) for k, x in dict(f).items()}


def unir(cid: int, op: int) -> int:
    p = previa(cid)
    if p["motivos"]:
        raise ValueError(p["motivos"][0])
    etapas = {e["ficha"]: e for e in p["etapas"]}
    fijas = _fijas()
    with engine.begin() as c:
        esperadas = sorted([cid] + [u["id"] for u in p["viejas"]])
        vivas = c.execute(text(f"SELECT id, estado, cedula FROM usuarios WHERE id IN ({','.join(map(str, esperadas))}) FOR UPDATE")).mappings().all()
        if len(vivas) != len(esperadas) or len({ficha_unica.limpio(x["cedula"]) for x in vivas}) != 1 or any(x["estado"] != "RETIRADO" for x in vivas if int(x["id"]) != cid):
            raise ValueError("Una de las fichas cambió mientras tanto: vuelve a abrir la vista previa")
        uid = int(c.execute(text("INSERT INTO iw_fichas_union (ficha, nombre, viejas, op, fecha) VALUES (:f,:n,:v,:o,NOW())"),
                            {"f": cid, "n": p["queda"]["nombre"] or "", "v": ", ".join(str(u["id"]) for u in p["viejas"]), "o": op}).lastrowid)
        for u in p["viejas"]:
            de = {"d": u["id"]}
            datos = {"usuarios": [_json(x) for x in c.execute(text("SELECT * FROM usuarios WHERE id=:d"), de).mappings()]}
            for t, col in ARCHIVAR.items():
                try:
                    datos[t] = [_json(x) for x in c.execute(text(f"SELECT * FROM `{t}` WHERE `{col}`=:d"), de).mappings()]
                except Exception as e:  # noqa: BLE001
                    if "doesn't exist" not in str(e):
                        raise
            for t, pk in p["pks"].items():
                c.execute(text(f"INSERT INTO iw_fichas_mov (union_id, tabla, fila, de) SELECT :u, :t, `{pk}`, :d FROM `{t}` WHERE `{MOVER[t]}`=:d"), {**de, "u": uid, "t": t})
                extra = ", estado=IF(estado='No pagado','anterior',estado)" if t == "facturas" else ", estado=IF(estado='no cobrado','anterior',estado)" if t == "saldos" else ""
                c.execute(text(f"UPDATE `{t}` SET `{MOVER[t]}`=:a{extra}{fijas.get(t, '')} WHERE `{MOVER[t]}`=:d"), {**de, "a": cid})
            c.execute(text("INSERT INTO iw_fichas_archivo (ficha_vieja, union_id, ficha, etapa, datos) VALUES (:d,:u,:f,:e,:j)"),
                      {**de, "u": uid, "f": cid, "e": json.dumps(etapas[u["id"]], ensure_ascii=False), "j": json.dumps(datos, ensure_ascii=False)})
            c.execute(text("UPDATE iw_fichas_archivo SET ficha=:f WHERE ficha=:d"), {**de, "f": cid})  # si a la vieja ya se le había unido otra
            for t, col in [("usuarios", "id")] + list(ARCHIVAR.items()):
                if datos.get(t):
                    c.execute(text(f"DELETE FROM `{t}` WHERE `{col}`=:d"), de)
    crud.log(cid, op, f"Fichas unidas: la Nº {', '.join(str(u['id']) for u in p['viejas'])} pasó a esta ficha con sus facturas, pagos e historial")
    return uid


def deshacer(uid: int, op: int) -> int:
    tablas()
    pks, fijas = _existentes(), _fijas()
    with engine.begin() as c:
        un = c.execute(text("SELECT * FROM iw_fichas_union WHERE id=:u AND deshecha IS NULL FOR UPDATE"), {"u": uid}).mappings().first()
        if not un:
            raise ValueError("Esa unión ya se deshizo o no existe")
        cid = int(un["ficha"])
        if c.execute(text("SELECT 1 FROM iw_fichas_union WHERE id>:u AND deshecha IS NULL AND (ficha=:f OR FIND_IN_SET(:f, REPLACE(viejas,' ',''))) LIMIT 1"), {"u": uid, "f": cid}).scalar():
            raise ValueError("Después se unieron más fichas a este cliente: deshaz primero la unión más reciente")
        for x in c.execute(text("SELECT ficha_vieja, datos FROM iw_fichas_archivo WHERE union_id=:u"), {"u": uid}).mappings().all():
            for t, fs in json.loads(x["datos"]).items():
                for f in fs:
                    c.execute(text(f"INSERT INTO `{t}` ({', '.join('`' + k + '`' for k in f)}) VALUES ({', '.join(f':p{i}' for i in range(len(f)))})"),
                              {f"p{i}": bytes.fromhex(v["hex"]) if isinstance(v, dict) else v for i, v in enumerate(f.values())})
        por = {}
        for m in c.execute(text("SELECT tabla, fila, de FROM iw_fichas_mov WHERE union_id=:u"), {"u": uid}).mappings():
            por.setdefault((m["tabla"], int(m["de"])), []).append(m["fila"])
        for (t, de), ids in por.items():
            if t not in pks:
                raise ValueError(f"Falta la tabla {t}: no se puede deshacer")
            extra = ", estado=IF(estado='anterior','No pagado',estado)" if t == "facturas" else ", estado=IF(estado='anterior','no cobrado',estado)" if t == "saldos" else ""
            for i in range(0, len(ids), 500):
                lote = ids[i:i + 500]
                c.execute(text(f"UPDATE `{t}` SET `{MOVER[t]}`=:de{extra}{fijas.get(t, '')} WHERE `{pks[t]}` IN ({', '.join(f':i{n}' for n in range(len(lote)))}) AND `{MOVER[t]}`=:a"),
                          {"de": de, "a": cid, **{f"i{n}": v for n, v in enumerate(lote)}})
        c.execute(text("DELETE FROM iw_fichas_archivo WHERE union_id=:u"), {"u": uid})
        c.execute(text("DELETE FROM iw_fichas_mov WHERE union_id=:u"), {"u": uid})
        c.execute(text("UPDATE iw_fichas_union SET deshecha=NOW(), deshecha_op=:o WHERE id=:u"), {"o": op, "u": uid})
    crud.log(cid, op, f"Unión de fichas deshecha: vuelve a existir la Nº {un['viejas']}")
    return cid


# ---------------------------------------------------------------- pantallas
def _ir(url, **q):
    return RedirectResponse(url + ("?" + "&".join(f"{k}={quote(str(v))}" for k, v in q.items()) if q else ""), status_code=303)


def _admin(request):
    from .temas_usuarios import _es_admin
    return _es_admin(request)


def _pag(request, **ctx):
    from .main import pagina
    return pagina(request, "unir_fichas.html", base=BASE, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""),
                  abierto=datetime.now() >= DESDE, desde=DESDE, hoy=date.today().isoformat(), **ctx)


def _negado(request):
    from .main import pagina
    return pagina(request, "sin_permiso.html", mensaje="Solo un administrador puede unir fichas de clientes.", status_code=403)


@r.get(BASE)
def lista(request: Request):
    if not _admin(request):
        return _negado(request)
    tablas()
    return _pag(request, titulo="Unir fichas repetidas", p=None, grupos=grupos(),
                hechas=filas("SELECT u.*, l.nombre quien FROM iw_fichas_union u LEFT JOIN login l ON l.id=u.op ORDER BY u.id DESC LIMIT 100"))


@r.get(BASE + "/{cid:int}")
def ver(request: Request, cid: int):
    if not _admin(request):
        return _negado(request)
    try:
        return _pag(request, titulo="Vista previa de la unión", p=previa(cid))
    except ValueError as e:
        return _ir(BASE, error=e)


@r.post(BASE + "/{cid:int}")
def unir_post(request: Request, cid: int):
    if not _admin(request):
        return _negado(request)
    if datetime.now() < DESDE:
        return _ir(BASE, error=f"Se habilita el {DESDE:%d/%m/%Y a las %H:%M}, después de la primera facturación automática")
    try:
        unir(cid, int(request.state.op["id"]))
    except ValueError as e:
        return _ir(f"{BASE}/{cid}", error=e)
    return _ir(f"/clientes/{cid}", tab="log", ok="Fichas unidas: revisa aquí su historia. Se puede deshacer en Ajustes › Unir fichas")


@r.post(BASE + "/deshacer/{uid:int}")
def deshacer_post(request: Request, uid: int):
    if not _admin(request):
        return _negado(request)
    try:
        deshacer(uid, int(request.state.op["id"]))
    except ValueError as e:
        return _ir(BASE, error=e)
    return _ir(BASE, ok="Unión deshecha: las fichas quedaron como estaban")


@r.post(BASE + "/deuda/{fid:int}/{accion}")
def deuda(request: Request, fid: int, accion: str):
    """Decidir sobre una factura de deuda anterior: cobrarla (vuelve a «No pagado» y cuenta como cualquier otra) o anularla."""
    if not _admin(request):
        return _negado(request)
    f = fila("SELECT idcliente FROM facturas WHERE id=:i AND estado='anterior'", i=fid)
    nuevo = {"cobrar": "No pagado", "anular": "anulado"}.get(accion)
    if not f or not nuevo:
        return _ir("/clientes", error="Esa factura no es una deuda anterior")
    with engine.begin() as c:
        c.execute(text("UPDATE facturas SET estado=:e WHERE id=:i AND estado='anterior'"), {"e": nuevo, "i": fid})
    crud.log(int(f["idcliente"]), int(request.state.op["id"]), f"Deuda anterior, factura Nº {fid}: " + ("se vuelve a cobrar" if accion == "cobrar" else "anulada"))
    return _ir(f"/clientes/{int(f['idcliente'])}", tab="facturacion", ok="Factura actualizada")
