"""Corporativo › Acta de instalación (Julio 30/12/2026): el formato que se firma al entregar el servicio, como el del contrato.

- Es el «Acta de Instalación» que menciona el contrato marco: deja constancia de la fecha de activación efectiva (desde ahí
  corren el plazo y la facturación), de los equipos con sus series y de los recursos de red entregados, con la conformidad del cliente.
- Sale de un contrato (trae cliente, empresa, contacto y sedes) o directo del cliente. Al elegir un servicio del sistema se
  llenan solos IP, PPPoE, router, OLT/puerto/VLAN y sus equipos; todo se puede corregir a mano.
- Lo que quede vacío sale en blanco en el PDF para llenarlo en el sitio; también hay un formato en blanco.
- Se guarda como documento corporativo de tipo «acta», por firmar; al subir el PDF firmado pasa a conforme y ya no se edita.

Solo documenta: no mueve stock del almacén ni escribe en los MikroTik, la OLT o el contrato. La clave PPPoE nunca se imprime.
"""
import ipaddress
import json
import logging
from datetime import date, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import text

from . import contratos as ct, corporativo as corp, proformas as pf, series_uso
from .db import engine, fila, filas, valor

r = APIRouter()
log = logging.getLogger(__name__)
BASE = "/corporativo/actas"
TRABAJOS = {"nueva": "Instalación nueva", "ampliacion": "Ampliación", "traslado": "Traslado", "cambio": "Cambio de equipo"}
MEDIOS = {"": "—", "fibra": "Fibra óptica", "radio": "Radioenlace", "utp": "Cobre / UTP", "otro": "Otro"}
ENTREGAS = {"": "—", "ip_vlan": "IP pública sobre VLAN", "pppoe": "PPPoE", "dhcp": "DHCP", "l2": "Transporte capa 2", "otro": "Otra"}
DUENOS = {"inventa": "INVENTA", "cliente": "Cliente"}
TIPOS_EQ = ("Router", "ONU / ONT", "Switch", "Módulo SFP", "Convertidor de medios", "Radio / antena", "ODF / roseta", "UPS", "Gabinete")
CHECKS = {"enlace": "El enlace quedó activo y con navegación", "velocidad": "Se midió la velocidad contratada en presencia del cliente",
          "recursos": "Se entregaron los recursos de red detallados", "orden": "Equipos y cableado quedaron fijados y ordenados",
          "energia": "Los equipos quedaron en un punto con energía estable", "soporte": "Se informaron los canales de soporte y atención de averías"}
SIMPLES = {"ciudad": 60, "cli_razon": 180, "cli_ruc": 15, "con_nombre": 120, "con_dni": 20, "con_cargo": 80, "con_telefono": 60, "con_correo": 150,
           "tec_nombre": 120, "tec_dni": 20, "tec_cargo": 80, "tec_telefono": 60, "hora_ini": 5, "hora_fin": 5}
ENLACE = {"sede": 80, "direccion": 250, "coord": 60, "ancho": 60, "medio": 10, "entrega": 10, "vlan": 30, "red": 50, "gw": 45, "rango": 95, "mask": 20,
          "dns": 95, "ipv6": 60, "pppoe": 80, "nodo": 100, "olt": 120, "nap": 80, "interfaz": 60, "potencia": 20, "bajada": 20, "subida": 20,
          "latencia": 20, "perdida": 20}
EQUIPO = {"tipo": 60, "modelo": 100, "serie": 60, "mac": 40, "cant": 10, "dueno": 10, "ubicacion": 100}


# ---------------------------------------------------------------- datos
def acta(did: int) -> dict | None:
    corp.tablas()
    x = fila("SELECT k.*, d.cliente_id, d.numero, d.estado, d.padre_id, d.empresa_id, p.numero contrato FROM iw_corp_actas k "
             "JOIN iw_corp_documentos d ON d.id=k.documento_id LEFT JOIN iw_corp_documentos p ON p.id=d.padre_id WHERE k.documento_id=:i", i=did)
    if not x:
        return None
    x = dict(x)
    x["d"] = {**json.loads(x["datos"] or "{}"), "numero": x["numero"], "contrato": x["contrato"] or ""}
    return x


def _numero(f: date) -> str:
    pre = f"AI-{f:%Y%m%d}-"
    usados = [corp._int(str(x["numero"])[len(pre):]) for x in filas("SELECT numero FROM iw_corp_documentos WHERE numero LIKE :p", p=pre + "%")]
    return f"{pre}{max(usados, default=0) + 1:02d}"


def contratos_de(cid: int) -> list[dict]:
    return filas("SELECT id, tipo, numero, titulo, inicio, empresa_id FROM iw_corp_documentos WHERE cliente_id=:c AND tipo IN ('contrato','orden') "
                 "AND estado NOT IN ('anulado','terminado') ORDER BY tipo='orden', id DESC", c=cid)


def servicios(cid: int) -> list[dict]:
    return filas("SELECT s.id, s.ip, s.pppuser, s.direccion, COALESCE(p.plan, s.descripcion) plan FROM tblservicios s "
                 "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:c AND s.tiposervicio='internet' ORDER BY s.id", c=cid)


def base(cid: int, padre: int) -> dict:
    """Datos de partida desde el contrato (si se hizo aquí) o desde la ficha corporativa del cliente."""
    b = ct.base_cliente(cid)
    k = ct.contrato(padre) if padre else None
    if k:
        b.update({x: v for x, v in k["d"].items() if v})
    elif padre:
        eid = int(valor("SELECT empresa_id FROM iw_corp_documentos WHERE id=:p", p=padre) or 0)
        b.update(ct._empresa(eid) if eid else {})
    hoy = date.today()
    d = {x: b.get(x) or "" for x in ("empresa_id", "emp_razon", "emp_ruc", "emp_domicilio", "ciudad", "cli_razon", "cli_ruc", "con_nombre", "con_cargo",
                                     "con_telefono", "con_correo")}
    if not d["con_nombre"]:  # sin contacto técnico: el representante del contrato
        d.update(con_nombre=b.get("rep1_nombre") or "", con_dni=b.get("rep1_dni") or "", con_cargo=b.get("rep1_cargo") or "",
                 con_correo=d["con_correo"] or b.get("rep1_correo") or "")
    d.update(numero=_numero(hoy), fecha=str(hoy), activacion="", trabajo="nueva", tec_cargo="Técnico instalador", padre_id=padre, equipos=[], checks=[],
             materiales="", observaciones="", enlaces=[])
    ss = servicios(cid)
    for n, s in enumerate(b.get("sedes") or []):
        mb = str(s.get("mbps") or "")
        d["enlaces"].append({"sede": s.get("sede") or "", "direccion": ", ".join(x for x in (s.get("direccion"), s.get("urb"), s.get("dist"), s.get("dep")) if x),
                             "ancho": f"{mb} Mbps" if mb and "bps" not in mb.lower() else mb, "servicio_id": int(ss[n]["id"]) if n < len(ss) else 0})
    if not d["enlaces"]:
        d["enlaces"] = [{"sede": "SEDE PRINCIPAL", "direccion": s["direccion"] or b.get("dom_dir") or "", "servicio_id": int(s["id"])} for s in ss[:10]] or \
                       [{"sede": "SEDE PRINCIPAL", "direccion": b.get("dom_dir") or "", "servicio_id": 0}]
    return d


def _onu(sn: str) -> dict:
    """La ONU en InventaOLT; vacío si no responde (el acta se puede llenar a mano)."""
    k = series_uso.clave(sn)
    if not k:
        return {}
    try:
        from . import olt
        return next((dict(o) for o in olt.datos()["onus"] if series_uso.clave(o.get("sn")) == k), {})
    except Exception as e:  # noqa: BLE001
        log.info("Acta: InventaOLT no respondió: %s", e)
        return {}


def _modelo_almacen(sn: str) -> dict:
    from . import kardex
    k = series_uso.clave(sn)
    if not k or not kardex.listo():
        return {}
    xs = filas("SELECT s.serie, s.estado, s.cliente_id, p.producto, u.nombre cliente FROM iw_alm_series s JOIN productos p ON p.id=s.producto_id "
               "LEFT JOIN usuarios u ON u.id=s.cliente_id WHERE s.serie=:s OR s.serie LIKE :k ORDER BY s.serie=:s DESC LIMIT 2",
               s="".join(c for c in sn.upper() if c.isalnum()), k=f"%{k}")
    return dict(xs[0]) if len(xs) == 1 or (xs and str(xs[0]["serie"]).upper() == sn.upper()) else {}


def de_servicio(cid: int, sid: int) -> dict:
    """Lo que el sistema ya sabe de un servicio: recursos de red y equipos instalados."""
    s = fila("SELECT s.*, sv.nodo router FROM tblservicios s LEFT JOIN server sv ON sv.id=s.nodo WHERE s.id=:s AND s.idcliente=:c", s=sid, c=cid)
    if not s:
        return {}
    limpio = lambda v: " ".join(str(v or "").split())  # noqa: E731
    sn = limpio(s["onu_sn"])
    o = _onu(sn)
    e = {"direccion": limpio(s["direccion"]), "coord": limpio(s["coordenadas"]), "pppoe": limpio(s["pppuser"]), "nodo": limpio(s["router"]),
         "red": limpio(s["ppp_routes"]) or limpio(s["ip"]), "gw": limpio(s["ppp_localaddress"]), "ipv6": limpio(s["ipv6"]),
         "entrega": "pppoe" if limpio(s["pppuser"]) else "", "medio": "fibra" if sn else ""}
    if o:
        e.update(olt=" · ".join(str(x) for x in (o.get("olt"), f"puerto {o['puerto']}" if o.get("puerto") else "", f"ONU {o['onu_id']}" if o.get("onu_id") else "") if x),
                 vlan=str(o.get("vlan") or ""), nap=str(o.get("odb") or ""), potencia=f"{o['dbm']:g} dBm" if o.get("dbm") is not None else "")
    eq, vistos = [], set()

    def suma(tipo, modelo, serie, mac=""):
        k = series_uso.clave(serie) or limpio(serie).upper()
        if k and k not in vistos:
            vistos.add(k)
            eq.append({"tipo": tipo, "modelo": limpio(modelo), "serie": limpio(serie), "mac": limpio(mac), "cant": "1", "dueno": "inventa"})

    if sn:
        suma("ONU / ONT", _modelo_almacen(sn).get("producto") or o.get("tipo"), sn, s["mac"])
    # los demás equipos se guardan por cliente, no por servicio
    for x in filas("SELECT a.serial_producto serie, a.mac_producto mac, p.producto FROM almacen a LEFT JOIN productos p ON p.id=a.productoid WHERE a.userid=:c", c=cid):
        suma("", x["producto"], x["serie"], x["mac"])
    from . import kardex
    if kardex.listo():
        for x in filas("SELECT s.serie, p.producto FROM iw_alm_series s JOIN productos p ON p.id=s.producto_id WHERE s.cliente_id=:c AND s.estado='cliente'", c=cid):
            suma("", x["producto"], x["serie"])
    return {"enlace": {k: v for k, v in e.items() if v}, "equipos": eq}


def faltan(d: dict) -> list[str]:
    out = [t for k, t in (("activacion", "fecha de activación"), ("con_nombre", "quién recibe por el cliente"), ("con_dni", "DNI de quien recibe"),
                          ("tec_nombre", "técnico responsable")) if not d.get(k)]
    if not d.get("equipos"):
        out.append("equipos instalados")
    elif any(not e.get("serie") for e in d["equipos"]):
        out.append("serie de algún equipo")
    if any(not (e.get("red") or e.get("pppoe") or e.get("vlan") or e.get("ipv6")) for e in d.get("enlaces") or [{}]):
        out.append("recursos de red")
    return out


# ---------------------------------------------------------------- PDF
def render(d: dict) -> str:
    from .main import plantillas
    emp = fila("SELECT * FROM iw_rrhh_empresas WHERE id=:e", e=d.get("empresa_id") or 0)
    act = corp._fecha(d.get("activacion"))
    return plantillas.get_template("acta_pdf.html").render(
        d=d, logo=pf._logo_data(dict(emp) if emp else None), TRABAJOS=TRABAJOS, MEDIOS=MEDIOS, ENTREGAS=ENTREGAS, DUENOS=DUENOS, CHECKS=CHECKS,
        enlaces=d.get("enlaces") or [{}], equipos=d.get("equipos") or [], fecha=corp._fecha(d.get("fecha")), activacion=act,
        fecha_larga=ct._fecha_larga(corp._fecha(d.get("fecha"))))


def _pdf(request, d: dict, nombre: str):
    from .pdf import como_pdf
    return como_pdf(request, HTMLResponse(render(d)), nombre)


# ---------------------------------------------------------------- formulario
def _hora(v) -> str:
    try:
        return datetime.strptime(str(v or "").strip()[:5], "%H:%M").strftime("%H:%M")
    except ValueError:
        return ""


def _filas_form(f, pre: str, campos: dict, tope: int) -> list[dict]:
    cols = {k: f.getlist(f"{pre}_{k}") for k in campos}
    n = min(max((len(v) for v in cols.values()), default=0), tope)
    return [{k: corp._txt(cols[k][i] if i < len(cols[k]) else "", m) for k, m in campos.items()} for i in range(n)]


def _leer(f, cid: int) -> dict:
    d = {k: corp._txt(f.get(k), n) for k, n in SIMPLES.items()}
    d.update(hora_ini=_hora(d["hora_ini"]), hora_fin=_hora(d["hora_fin"]))
    eid = corp._int(f.get("empresa_id"))
    emp = ct._empresa(eid)
    d.update(empresa_id=eid, emp_razon=emp.get("emp_razon", ""), emp_ruc=emp.get("emp_ruc", ""), emp_domicilio=emp.get("emp_domicilio", ""),
             numero=corp._txt(f.get("numero"), 40), fecha=str(corp._fecha(f.get("fecha")) or date.today()), activacion=str(corp._fecha(f.get("activacion")) or ""),
             trabajo=f.get("trabajo") if f.get("trabajo") in TRABAJOS else "nueva", padre_id=corp._int(f.get("padre_id")),
             checks=[k for k in CHECKS if k in f.getlist("checks")], materiales=pf._lineas(f.get("materiales"), 2000), observaciones=pf._lineas(f.get("observaciones"), 3000))
    suyos = {int(s["id"]) for s in servicios(cid)}
    d["enlaces"] = _filas_form(f, "e", {**ENLACE, "servicio_id": 11}, 30)
    for e in d["enlaces"]:
        e["servicio_id"] = corp._int(e["servicio_id"]) if corp._int(e["servicio_id"]) in suyos else 0
        e["medio"], e["entrega"] = e["medio"] if e["medio"] in MEDIOS else "", e["entrega"] if e["entrega"] in ENTREGAS else ""
    d["enlaces"] = [e for e in d["enlaces"] if any(v for k, v in e.items() if k != "sede")]
    d["equipos"] = [e for e in _filas_form(f, "q", EQUIPO, 60) if e["tipo"] or e["modelo"] or e["serie"] or e["mac"]]
    for e in d["equipos"]:
        e["dueno"], e["cant"] = e["dueno"] if e["dueno"] in DUENOS else "inventa", e["cant"] or "1"
    return d


def _error(d: dict, cid: int, did: int) -> str:
    if not d["cli_razon"] or not d["cli_ruc"]:
        return "Faltan la razón social o el RUC del cliente"
    if not d["emp_razon"]:
        return "Elige la empresa de INVENTA"
    if not d["enlaces"]:
        return "Agrega al menos una sede con sus datos"
    if d["padre_id"] and not valor("SELECT id FROM iw_corp_documentos WHERE id=:p AND cliente_id=:c AND tipo IN ('contrato','orden')", p=d["padre_id"], c=cid):
        return "Ese contrato no es de este cliente"
    if valor("SELECT id FROM iw_corp_documentos WHERE numero=:n AND tipo='acta' AND id<>:i", n=d["numero"], i=did):
        return f"Ya existe el acta {d['numero']}; usa otro número"
    for e in d["enlaces"]:
        for k, t in (("red", "red IPv4"), ("ipv6", "red IPv6")):
            if e[k]:
                try:
                    red = ipaddress.ip_network(e[k], strict=False)
                    assert red.version == (4 if k == "red" else 6)
                except (ValueError, AssertionError):
                    return f"{e['sede'] or 'Sede'}: «{e[k]}» no es una {t} válida. Ejemplo: {'170.81.240.8/29' if k == 'red' else '2803:1234::/48'}"
    vistas = set()
    for e in d["equipos"]:
        s = e["serie"].upper()
        if s and s in vistas:
            return f"La serie {e['serie']} está repetida en los equipos"
        vistas.add(s)
    return ""


def _form(request, d: dict, cid: int, did: int = 0, error: str = ""):
    return corp._pagina(request, "acta_form.html", titulo=f"Acta {d['numero']}" if did else "Nueva acta de instalación", d=d, cid=cid, did=did, err=error,
                        faltan=faltan(d) if did else [], emps=[{"id": int(e["id"]), "nombre": corp._nombre_emp(e)} for e in corp.empresas()],
                        docs=contratos_de(cid), servs=servicios(cid), operadores=corp.operadores(), TRABAJOS=TRABAJOS, MEDIOS=MEDIOS, ENTREGAS=ENTREGAS,
                        DUENOS=DUENOS, CHECKS=CHECKS, TIPOS_EQ=TIPOS_EQ, TIPOS=corp.TIPOS)


@r.get(BASE + "/nuevo", response_class=HTMLResponse)
def nuevo(request: Request, cliente: int = 0, contrato: int = -1):
    """contrato: id del contrato u orden; 0 = sin contrato; sin el dato, el último contrato del cliente."""
    ct.tablas()
    if contrato > 0:
        x = fila("SELECT cliente_id FROM iw_corp_documentos WHERE id=:i AND tipo IN ('contrato','orden')", i=contrato)
        if not x:
            return corp._ir(corp.BASE + "/documentos", error="Contrato no encontrado")
        cliente = int(x["cliente_id"])
    if not valor("SELECT id FROM usuarios WHERE id=:c", c=cliente):
        return corp._ir(corp.BASE + "/documentos", error="Cliente no encontrado")
    if contrato < 0:
        contrato = int((contratos_de(cliente) or [{"id": 0}])[0]["id"])
    return _form(request, base(cliente, contrato), cliente)


async def _guardar(request: Request, did: int):
    ct.tablas()
    f, op = await request.form(), corp._op(request)
    k = acta(did) if did else None
    if did and (not k or k["estado"] != "por_firmar"):
        return corp._ir(f"{BASE}/{did}" if k else corp.BASE + "/documentos", error="Esa acta ya no se puede editar")
    cid = int(k["cliente_id"]) if k else corp._int(f.get("cliente"))
    if not valor("SELECT id FROM usuarios WHERE id=:c", c=cid):
        return corp._ir(corp.BASE + "/documentos", error="Cliente no encontrado")
    d = _leer(f, cid)
    d["numero"] = d["numero"] or _numero(corp._fecha(d["fecha"]))
    err = _error(d, cid, did)
    if err:
        return _form(request, d, cid, did, err)
    anchos = " + ".join(dict.fromkeys(e["ancho"] for e in d["enlaces"] if e["ancho"]))
    doc = {"numero": d["numero"], "titulo": (TRABAJOS[d["trabajo"]] + (f" · {anchos}" if anchos else ""))[:200], "padre_id": d["padre_id"],
           "empresa_id": d["empresa_id"], "inicio": corp._fecha(d["activacion"])}
    datos = json.dumps(d, ensure_ascii=False)
    with engine.begin() as c:
        if did:
            c.execute(text("UPDATE iw_corp_documentos SET " + ", ".join(f"{x}=:{x}" for x in doc) + ", actualizado=NOW() WHERE id=:id"), {**doc, "id": did})
            c.execute(text("UPDATE iw_corp_actas SET datos=:d, actualizado=NOW() WHERE documento_id=:id"), {"d": datos, "id": did})
            c.execute(text("DELETE FROM iw_corp_doc_servicios WHERE documento_id=:id"), {"id": did})
        else:
            did = c.execute(text("INSERT INTO iw_corp_documentos (cliente_id, tipo, estado, tolerancia, creado_por, " + ", ".join(doc) + ") VALUES (:c, 'acta', "
                                 "'por_firmar', 0, :op, " + ", ".join(":" + x for x in doc) + ")"), {**doc, "c": cid, "op": op}).lastrowid
            c.execute(text("INSERT INTO iw_corp_actas (documento_id, datos) VALUES (:id, :d)"), {"id": did, "d": datos})
            c.execute(text("INSERT INTO iw_corp_clientes (cliente_id, activo, responsable_id, empresa_id, creado_por) VALUES (:c, 1, :o, :e, :o) "
                           "ON DUPLICATE KEY UPDATE activo=1"), {"c": cid, "o": op, "e": d["empresa_id"]})
        for s in {e["servicio_id"] for e in d["enlaces"]} - {0}:
            c.execute(text("INSERT INTO iw_corp_doc_servicios (documento_id, servicio_id) VALUES (:d, :s)"), {"d": did, "s": s})
    corp._log(cid, op, f"Acta de instalación {d['numero']} {'editada' if k else 'creada'}")
    return corp._ir(f"{BASE}/{did}", ok="Acta guardada")


@r.post(BASE + "/nuevo")
async def crear(request: Request):
    return await _guardar(request, 0)


@r.get(BASE + "/{did:int}/editar", response_class=HTMLResponse)
def editar(request: Request, did: int):
    k = acta(did)
    if not k:
        return corp._ir(corp.BASE + "/documentos", error="Acta no encontrada")
    if k["estado"] != "por_firmar":
        return corp._ir(f"{BASE}/{did}", error="El acta ya está firmada: para un cambio posterior haz una nueva")
    return _form(request, k["d"], int(k["cliente_id"]), did)


@r.post(BASE + "/{did:int}/editar")
async def guardar(request: Request, did: int):
    return await _guardar(request, did)


# ---------------------------------------------------------------- ayudas del formulario
@r.get(BASE + "/servicio.json")
def servicio_json(cliente: int = 0, servicio: int = 0):
    return JSONResponse(de_servicio(cliente, servicio))


@r.get(BASE + "/serie.json")
def serie_json(s: str = "", cliente: int = 0):
    """Modelo del equipo por su serie, y aviso si figura en otro cliente."""
    s = corp._txt(s, 60)
    a, o = _modelo_almacen(s), _onu(s)
    otro = int(a.get("cliente_id") or 0) if a.get("estado") == "cliente" else int(o.get("idcliente") or 0)
    return JSONResponse({"modelo": a.get("producto") or o.get("tipo") or "", "onu": bool(o),
                         "aviso": f"Esa serie figura en otro cliente: {a.get('cliente') if a.get('estado') == 'cliente' else o.get('cliente')}" if otro and otro != cliente else ""})


# ---------------------------------------------------------------- ver y PDF
@r.get(BASE + "/{did:int}", response_class=HTMLResponse)
def ver(request: Request, did: int):
    k = acta(did)
    if not k:
        return corp._ir(corp.BASE + "/documentos", error="Acta no encontrada")
    padre = fila("SELECT id, tipo, numero, inicio FROM iw_corp_documentos WHERE id=:p", p=k["padre_id"]) if k["padre_id"] else None
    if padre:
        padre = {**padre, "hecho": bool(valor("SELECT documento_id FROM iw_corp_contratos WHERE documento_id=:p", p=padre["id"]))}
    return corp._pagina(request, "acta_ver.html", titulo=f"Acta {k['numero']}", k=k, d=k["d"], faltan=faltan(k["d"]), padre=padre, activacion=corp._fecha(k["d"].get("activacion")),
                        sit=corp.situacion({"tipo": "acta", "estado": k["estado"]}), archivos=filas("SELECT * FROM iw_corp_doc_archivos WHERE documento_id=:d ORDER BY id", d=did),
                        ed=corp.puede(request, "documentos/editar"), TRABAJOS=TRABAJOS, DUENOS=DUENOS, MEDIOS=MEDIOS, ENTREGAS=ENTREGAS)


@r.get(BASE + "/{did:int}/pdf")
def pdf(request: Request, did: int):
    k = acta(did)
    if not k:
        return HTMLResponse("Acta no encontrada", status_code=404)
    return _pdf(request, k["d"], f"Acta de instalación {k['numero']}")


@r.get(BASE + "/blanco/pdf")
def blanco(request: Request):
    """Formato en blanco, para llenar a mano."""
    ct.tablas()
    d = ct._empresa(int(valor("SELECT id FROM iw_rrhh_empresas WHERE activa=1 ORDER BY id LIMIT 1") or 0))
    return _pdf(request, d, "Formato de acta de instalación")
