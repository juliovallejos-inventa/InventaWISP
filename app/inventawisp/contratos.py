"""Corporativo › Contratos (Julio 21/12/2026): contrato marco de arrendamiento de circuitos para internet dedicado.

- La plantilla (cláusulas y condiciones) es el documento de Julio, ajustado a la Norma de Condiciones de Uso de OSIPTEL
  (Res. 132-2025-CD, vigente desde el 27/06/2026). Se edita en Corporativo › Plantilla de contrato.
- El contrato nace de una proforma aceptada, de un cliente corporativo o como renovación de otro contrato. Trae lo que ya
  se sabe y pide lo que falta (representante legal, domicilios, sedes, plazo).
- Cada contrato guarda SUS datos y SU texto (tabla iw_corp_contratos): si después cambia el representante legal, el
  domicilio o la plantilla, los contratos anteriores quedan como se firmaron.
- Se registra como documento corporativo «por firmar»; al subir el PDF firmado pasa a vigente y ya no se edita.

No emite comprobantes, no toca los MikroTik ni crea servicios.
"""
import html as _h
import json
import os
import re
import sys
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import text

from . import contrato_normal as cn, corporativo as corp, proformas as pf
from .db import engine, fila, filas, una_vez, valor

r = APIRouter()
BASE = "/corporativo/contratos"
PLANTILLA = "/corporativo/plantillas"
TXT = os.path.join(os.path.dirname(__file__), "contratos_txt")
PLAZOS = (6, 12, 24, 36)
OPERACION = {"nuevo": "Nuevo", "ampliacion": "Ampliación", "renovacion": "Renovación"}
MESES = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()
SIMPLES = {  # campo: largo máximo
    "ciudad": 60, "emp_razon": 180, "emp_ruc": 11, "emp_domicilio": 200, "emp_firma": 120, "emp_firma_dni": 20, "emp_firma_cargo": 80, "emp_web": 120,
    "cli_razon": 180, "cli_ruc": 15, "cli_comercial": 120, "cli_telefono": 60,
    "rep1_nombre": 120, "rep1_dni": 20, "rep1_cargo": 80, "rep1_correo": 150, "rep1_poder": 150,
    "rep2_nombre": 120, "rep2_dni": 20, "rep2_cargo": 80, "rep2_correo": 150, "rep2_poder": 150,
    "con_nombre": 120, "con_cargo": 80, "con_telefono": 60, "con_correo": 150,
    "dom_dir": 200, "dom_urb": 100, "dom_dist": 100, "dom_dep": 60, "dom_cp": 10,
    "fac_dir": 200, "fac_urb": 100, "fac_dist": 100, "fac_dep": 60, "fac_cp": 10}
SEDE = {"sede": 80, "direccion": 200, "urb": 100, "dist": 100, "dep": 60, "plan": 120, "mbps": 20, "garantizado": 10}


@una_vez
def tablas():
    pf.tablas()
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_plantillas (id INT AUTO_INCREMENT PRIMARY KEY, clave VARCHAR(30) NOT NULL UNIQUE, "
            "nombre VARCHAR(150) NOT NULL DEFAULT '', clausulas MEDIUMTEXT, condiciones MEDIUMTEXT, version INT NOT NULL DEFAULT 1, "
            "actualizado DATETIME NULL, por INT NOT NULL DEFAULT 0) DEFAULT CHARSET=utf8mb4"))
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_corp_contratos (documento_id INT PRIMARY KEY, proforma_id INT NOT NULL DEFAULT 0, "
            "plantilla_version INT NOT NULL DEFAULT 1, datos MEDIUMTEXT, clausulas MEDIUMTEXT, condiciones MEDIUMTEXT, "
            "actualizado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY k_p (proforma_id)) DEFAULT CHARSET=utf8mb4"))
        c.execute(text("INSERT IGNORE INTO iw_corp_plantillas (clave, nombre, clausulas, condiciones, actualizado) VALUES ('circuitos', "
                       "'Arrendamiento de circuitos para internet dedicado', :a, :b, NOW()) "
                       "ON DUPLICATE KEY UPDATE clausulas=IF(por=0, VALUES(clausulas), clausulas), condiciones=IF(por=0, VALUES(condiciones), condiciones)"), {"a": _original("clausulas"), "b": _original("condiciones")})


def _original(parte: str) -> str:
    with open(os.path.join(TXT, f"circuitos_{parte}.txt"), encoding="utf-8") as fh:
        return fh.read()


def plantilla() -> dict:
    tablas()
    return dict(fila("SELECT p.*, l.nombre autor FROM iw_corp_plantillas p LEFT JOIN login l ON l.id=p.por WHERE p.clave='circuitos'"))


# ---------------------------------------------------------------- texto → HTML
def _caja(marcada: bool) -> str:
    return f'<span class="ck">{"X" if marcada else "&nbsp;"}</span>'


def _opciones(pares, elegido) -> str:
    return '<span class="ops">' + "".join(f"<span>{_caja(k == elegido)} {_h.escape(t)}</span>" for k, t in pares) + "</span>"


def variables(d: dict) -> dict:
    """Lo que se puede usar en la plantilla como {{nombre}} (valores ya en HTML seguro)."""
    plazo = d.get("plazo")
    ops = [(0, "Plazo indeterminado")] + [(m, f"{m} meses") for m in PLAZOS]
    if plazo and plazo not in PLAZOS:
        ops.append((plazo, f"{plazo} meses"))
    v = {k: _h.escape(str(d.get(k) or "")) for k in SIMPLES}
    v.update(numero=_h.escape(str(d.get("numero") or "")), plazo_meses=str(plazo or ""), plazo_instalacion=str(d.get("plazo_instalacion") or ""),
             tipo_dias="hábiles" if d.get("tipo_dias") != "calendario" else "calendario",
             plazo_casillas=_opciones(ops, plazo),
             publicidad_casillas=_opciones([("si", "Deseo recibir"), ("no", "No deseo recibir")], d.get("publicidad")))
    return v


def _cuerpo(txt: str, d: dict) -> str:
    """Formato de la plantilla: «# » título, «- » numeral, «-- » literal, «| a | b |» tabla, {{variable}}; lo demás, párrafo."""
    v = variables(d)

    def en(s):
        return re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: v.get(m.group(1)) or '<span class="vac"></span>', _h.escape(s, quote=False))

    out, n, k, l, tabla = [], 0, 0, 0, []

    def cerrar_tabla():
        if tabla:
            cab, *res = tabla
            out.append('<table class="sla"><tr>' + "".join(f"<th>{en(x)}</th>" for x in cab) + "</tr>"
                       + "".join("<tr>" + "".join(f"<td>{en(x)}</td>" for x in f) + "</tr>" for f in res) + "</table>")
            tabla.clear()

    for ln in (txt or "").replace("\r", "").split("\n"):
        s = ln.strip()
        if s.startswith("|"):
            tabla.append([x.strip() for x in s.strip("|").split("|")])
            continue
        cerrar_tabla()
        if not s:
            continue
        if s.startswith("# "):
            m = re.match(r"# (\d+)\.", s)
            n, k, l = int(m.group(1)) if m else n + 1, 0, 0
            out.append(f"<h2>{en(s[2:])}</h2>")
        elif s.startswith("-- "):
            l += 1
            out.append(f'<div class="it lit"><span>{chr(96 + min(l, 26))})</span><p>{en(s[3:])}</p></div>')
        elif s.startswith("- "):
            k, l = k + 1, 0
            out.append(f'<div class="it"><span>{n}.{k}</span><p>{en(s[2:])}</p></div>')
        else:
            out.append(f"<p>{en(s)}</p>")
    cerrar_tabla()
    return "\n".join(out)


def _fecha_larga(f) -> str:
    return f"{f.day} días del mes de {MESES[f.month - 1]} de {f.year}" if f else ""


def render(d: dict, clausulas: str, condiciones: str, borrador: bool = False) -> str:
    from .main import plantillas
    emp = fila("SELECT * FROM iw_rrhh_empresas WHERE id=:e", e=d.get("empresa_id") or 0)
    sedes = d.get("sedes") or [{}]
    return plantillas.get_template("contrato_pdf.html").render(
        d=d, logo=pf._logo_data(dict(emp) if emp else None), sedes=sedes, sim="US$" if d.get("moneda") == "USD" else "S/",
        t_unico=sum(float(s.get("unico") or 0) for s in sedes), t_fijo=sum(float(s.get("fijo") or 0) for s in sedes),
        clausulas=_cuerpo(clausulas, d), condiciones=_cuerpo(condiciones, d), fecha_larga=_fecha_larga(corp._fecha(d.get("fecha"))),
        OPERACION=OPERACION, borrador=borrador)


# ---------------------------------------------------------------- datos de partida
def _ubigeo(direccion: str) -> dict:
    """Separa «CALLE … LAMBAYEQUE - CHICLAYO - LA VICTORIA» (formato SUNAT) cuando se reconoce; si no, deja todo en la dirección."""
    s = " ".join(str(direccion or "").split())
    p = [x.strip() for x in s.split(" - ")]
    if len(p) >= 3:
        cab, prov, dist = " - ".join(p[:-2]), p[-2], p[-1]
        for dep in ("AMAZONAS", "ANCASH", "APURIMAC", "AREQUIPA", "AYACUCHO", "CAJAMARCA", "CALLAO", "CUSCO", "HUANCAVELICA", "HUANUCO", "ICA", "JUNIN",
                    "LA LIBERTAD", "LAMBAYEQUE", "LIMA", "LORETO", "MADRE DE DIOS", "MOQUEGUA", "PASCO", "PIURA", "PUNO", "SAN MARTIN", "TACNA",
                    "TUMBES", "UCAYALI"):
            if cab.upper().endswith(" " + dep):
                return {"dir": cab[:-len(dep)].strip(" ,-"), "dist": f"{dist} - {prov}" if dist.upper() != prov.upper() else dist, "dep": dep}
    return {"dir": s, "dist": "", "dep": ""}


def contrato(did: int) -> dict | None:
    tablas()
    x = fila("SELECT k.*, d.cliente_id, d.numero, d.estado, d.padre_id, d.inicio, d.meses, d.vence, d.empresa_id FROM iw_corp_contratos k "
             "JOIN iw_corp_documentos d ON d.id=k.documento_id WHERE k.documento_id=:i", i=did)
    if not x:
        return None
    x = dict(x)
    x["d"] = json.loads(x["datos"] or "{}")
    return x


def ultimo(cid: int, sin: int = 0) -> dict | None:
    """Último contrato hecho aquí para el cliente (de ahí salen los datos del siguiente)."""
    i = valor("SELECT k.documento_id FROM iw_corp_contratos k JOIN iw_corp_documentos d ON d.id=k.documento_id "
              "WHERE d.cliente_id=:c AND d.id<>:s AND d.estado<>'anulado' ORDER BY d.id DESC LIMIT 1", c=cid, s=sin)
    return contrato(int(i)) if i else None


def _empresa(eid: int) -> dict:
    """Datos de la empresa del grupo; quién firma sale de Empresas del grupo y, si está vacío, del último contrato de esa empresa."""
    e = fila("SELECT * FROM iw_rrhh_empresas WHERE id=:e", e=eid)
    if not e:
        return {}
    d = {"empresa_id": int(e["id"]), "emp_razon": e["razon_social"] or "", "emp_ruc": e["ruc"] or "", "emp_domicilio": e.get("direccion") or "",
         "emp_web": e.get("web") or ""}
    ant = fila("SELECT k.datos FROM iw_corp_contratos k JOIN iw_corp_documentos d ON d.id=k.documento_id WHERE d.empresa_id=:e ORDER BY d.id DESC LIMIT 1", e=eid)
    if ant:
        a = json.loads(ant["datos"] or "{}")
        d.update({k: a.get(k) or d.get(k, "") for k in ("emp_firma", "emp_firma_dni", "emp_firma_cargo", "ciudad")})
        d["emp_domicilio"] = d["emp_domicilio"] or a.get("emp_domicilio") or ""
    elif e["ruc"] == "20538955061":  # como en el modelo de contrato de Julio
        d.update(emp_firma="Julio Arnulfo Vallejos Torres", emp_firma_cargo="Gerente General")
    if e.get("firma"):
        d.update(emp_firma=e["firma"], emp_firma_dni=e.get("firma_dni") or "", emp_firma_cargo=e.get("firma_cargo") or "")
    return d


def _numero(f: date) -> str:
    """Igual que el modelo: fecha y correlativo del día, 20260831-01."""
    pre = f"{f:%Y%m%d}-"
    usados = [corp._int(str(x["numero"])[len(pre):]) for x in filas("SELECT numero FROM iw_corp_documentos WHERE numero LIKE :p", p=pre + "%")]
    return f"{pre}{max(usados, default=0) + 1:02d}"


def _igv(p: dict, x) -> float:
    m = pf._d(x)
    return float(pf._r2(m if p["precios_igv"] else m * (1 + pf.IGV)))


def base_cliente(cid: int) -> dict:
    u = dict(fila("SELECT * FROM usuarios WHERE id=:c", c=cid) or {})
    k = dict(fila("SELECT * FROM iw_corp_clientes WHERE cliente_id=:c", c=cid) or {})
    dom = _ubigeo(u.get("direccion_principal") or u.get("direccion") or "")
    d = {"fecha": str(date.today()), "ciudad": "Chiclayo", "moneda": "PEN", "plazo": 12, "plazo_instalacion": 7, "tipo_dias": "hábiles", "operacion": "nuevo",
         "cli_razon": k.get("razon_social") or u.get("nombre") or "", "cli_ruc": k.get("ruc") or u.get("cedula") or "",
         "cli_comercial": k.get("nombre_comercial") or "", "cli_telefono": u.get("movil") or u.get("telefono") or "",
         "dom_dir": dom["dir"], "dom_dist": dom["dist"], "dom_dep": dom["dep"], "autorizados": [], "sedes": []}
    d.update(_empresa(int(k.get("empresa_id") or 0) or int(valor("SELECT id FROM iw_rrhh_empresas WHERE activa=1 ORDER BY id LIMIT 1") or 0)))
    cs = [dict(x) for x in filas("SELECT * FROM iw_corp_contactos WHERE cliente_id=:c AND activo=1 ORDER BY id", c=cid)]
    firma = next((x for x in cs if "firma" in (x["roles"] or "").split(",")), None)
    if firma:
        d.update(rep1_nombre=firma["nombre"], rep1_cargo=firma["cargo"], rep1_correo=firma["correo"])
    otro = next((x for x in cs if "comercial" in (x["roles"] or "") or "tecnico" in (x["roles"] or "")), None)
    if otro:
        d.update(con_nombre=otro["nombre"], con_cargo=otro["cargo"], con_telefono=otro["celular"] or otro["telefono"], con_correo=otro["correo"])
    d["autorizados"] = [{"nombre": x["nombre"], "relacion": x["cargo"], "numero": x["celular"] or x["telefono"]} for x in cs if x is not firma][:3]
    ant = ultimo(cid)
    if ant:  # datos del cliente que ya se llenaron una vez (los de la ficha mandan en RUC y razón social)
        d.update({c: v for c, v in ant["d"].items() if v and c.startswith(("rep1_", "rep2_", "con_", "dom_", "fac_"))})
        d["autorizados"] = ant["d"].get("autorizados") or d["autorizados"]
    return d


def de_proforma(p: dict) -> dict:
    items = [dict(x) for x in filas("SELECT * FROM iw_corp_proforma_items WHERE proforma_id=:p ORDER BY orden, id", p=p["id"])]
    d = base_cliente(int(p["cliente_id"]))
    d.update(_empresa(int(p["empresa_id"])))
    d.update(cli_razon=d["cli_razon"] or p["cli_razon"], cli_ruc=d["cli_ruc"] or p["cli_ruc"], cli_telefono=d["cli_telefono"] or p["cli_telefono"])
    if not d["dom_dir"]:
        dom = _ubigeo(p["cli_direccion"])
        d.update(dom_dir=dom["dir"], dom_dist=dom["dist"], dom_dep=dom["dep"])
    if not d.get("con_nombre") and p["cli_atencion"]:
        d.update(con_nombre=p["cli_atencion"], con_correo=p["cli_correo"], con_telefono=p["cli_telefono"])
    if not d.get("rep1_correo") and not d.get("con_correo"):
        d["con_correo"] = p["cli_correo"]
    d.update(moneda=p["moneda"], plazo=int(p["permanencia"] or 0), plazo_instalacion=int(p["plazo_instalacion"] or 7), tipo_dias="calendario")
    men, uni = [i for i in items if i["clase"] == "mensual"], [i for i in items if i["clase"] == "unico"]
    n_uni = sum(float(i["cantidad"]) for i in uni)
    t_uni = sum((pf._d(i["cantidad"]) * pf._d(i["precio"]) for i in uni), pf.Decimal("0"))
    reparte = bool(men) and len(uni) == 1 and n_uni == len(men)  # una instalación por servicio
    for n, i in enumerate(men):
        m = re.search(r"([\d.,]+)\s*(Mbps|Gbps|MB|GB)", i["descripcion"] + " " + (p["ancho_banda"] or ""), re.I)
        unico = uni[0]["precio"] if reparte else (t_uni if n == 0 else 0)
        d["sedes"].append({"sede": "SEDE PRINCIPAL" if n == 0 else f"SEDE {n + 1}", "direccion": d["dom_dir"] if n == 0 else "", "urb": "",
                           "dist": d["dom_dist"] if n == 0 else "", "dep": d["dom_dep"] if n == 0 else "", "plan": "INTERNET DEDICADO",
                           "mbps": (m.group(1) if m.group(2).lower().startswith("m") else f"{m.group(1)} Gbps") if m else "", "garantizado": "100%",
                           "unico": _igv(p, unico), "fijo": _igv(p, i["precio"])})
    d["particulares"] = "\n".join(list(dict.fromkeys(x.strip() for i in items for x in (i["detalle"] or "").splitlines() if x.strip()))
                                  + [f"Propuesta aceptada: proforma {p['numero']}."])
    return d


def faltan(d: dict) -> list[str]:
    """Datos obligatorios (los del asterisco en el modelo) que aún están vacíos."""
    out = [t for k, t in (("rep1_nombre", "representante legal"), ("rep1_dni", "DNI del representante"), ("rep1_cargo", "cargo del representante"),
                          ("dom_dir", "domicilio legal"), ("dom_dist", "distrito"), ("dom_dep", "departamento"), ("emp_firma", "quién firma por INVENTA"),
                          ("emp_domicilio", "domicilio de INVENTA")) if not d.get(k)]
    if any(not s.get("direccion") for s in d.get("sedes") or []):
        out.append("dirección de cada sede")
    if not (d.get("rep1_correo") or d.get("con_correo")):
        out.append("un correo para los recibos")
    return out


# ---------------------------------------------------------------- formulario
def _leer(f) -> dict:
    d = {k: corp._txt(f.get(k), n) for k, n in SIMPLES.items()}
    d.update(empresa_id=corp._int(f.get("empresa_id")), numero=corp._txt(f.get("numero"), 40), fecha=str(corp._fecha(f.get("fecha")) or date.today()),
             inicio=str(corp._fecha(f.get("inicio")) or ""), moneda="USD" if f.get("moneda") == "USD" else "PEN",
             operacion=f.get("operacion") if f.get("operacion") in OPERACION else "nuevo",
             plazo=max(0, min(corp._int(f.get("plazo")), 120)), plazo_instalacion=max(0, min(corp._int(f.get("plazo_instalacion"), 7), 365)),
             tipo_dias="calendario" if f.get("tipo_dias") == "calendario" else "hábiles",
             filtro=f.get("filtro") if f.get("filtro") in ("si", "no") else "", publicidad=f.get("publicidad") if f.get("publicidad") in ("si", "no") else "",
             devolucion=f.get("devolucion") if f.get("devolucion") in ("cuenta", "recibo") else "", devolucion_cuenta=corp._txt(f.get("devolucion_cuenta"), 120),
             particulares=pf._lineas(f.get("particulares"), 4000))
    au = zip(f.getlist("a_nombre"), f.getlist("a_relacion"), f.getlist("a_numero"))
    d["autorizados"] = [{"nombre": corp._txt(a, 120), "relacion": corp._txt(b, 80), "numero": corp._txt(c, 60)} for a, b, c in au if corp._txt(a)][:6]
    cols = {k: f.getlist("s_" + k) for k in [*SEDE, "unico", "fijo"]}
    d["sedes"] = []
    for i in range(min(len(cols["plan"]), 30)):
        s = {k: corp._txt(cols[k][i] if i < len(cols[k]) else "", n) for k, n in SEDE.items()}
        s.update({k: max(0.0, corp._num(cols[k][i] if i < len(cols[k]) else 0)) for k in ("unico", "fijo")})
        if s["direccion"] or s["mbps"] or s["fijo"] or s["unico"]:
            d["sedes"].append(s)
    return d


def _pagina(request, nombre, **ctx):
    return corp._pagina(request, nombre, **ctx)


def _form(request, d: dict, cid: int, did: int = 0, proforma=None, renovar=None, error: str = ""):
    ant = ultimo(cid, did)
    emps = [{**_empresa(int(e["id"])), "nombre": corp._nombre_emp(e)} for e in corp.empresas()]
    return _pagina(request, "contrato_form.html", titulo=(f"Contrato {d.get('numero')}" if did else "Nuevo contrato"), d=d, cid=cid, did=did,
                   proforma=proforma, renovar=renovar, err=error, faltan=faltan(d) if did else [], emps=emps, OPERACION=OPERACION, PLAZOS=PLAZOS,
                   ant={"numero": ant["numero"], "rep": ant["d"].get("rep1_nombre")} if ant and ant["d"].get("rep1_nombre") else None)


def _origen(request, pid: int, rid: int, cid: int):
    """(cliente, proforma, contrato que se renueva) o el error que corresponda."""
    p = ren = None
    if pid:
        p = fila("SELECT * FROM iw_corp_proformas WHERE id=:i", i=pid)
        if not pf._puede_ver(request, p):
            raise ValueError("Proforma no encontrada")
        p = dict(p)
        if not p["cliente_id"]:
            raise ValueError("La proforma no tiene un cliente registrado")
        cid = int(p["cliente_id"])
    elif rid:
        ren = fila("SELECT * FROM iw_corp_documentos WHERE id=:i AND tipo='contrato'", i=rid)
        if not ren:
            raise ValueError("Contrato no encontrado")
        ren = dict(ren)
        cid = int(ren["cliente_id"])
    if not valor("SELECT id FROM usuarios WHERE id=:c", c=cid):
        raise ValueError("Cliente no encontrado")
    return cid, p, ren


@r.get(BASE + "/nuevo", response_class=HTMLResponse)
def nuevo(request: Request, proforma: int = 0, cliente: int = 0, renovar: int = 0, formato: str = ""):
    tablas()
    try:
        cid, p, ren = _origen(request, proforma, renovar, cliente)
    except ValueError as e:
        return corp._ir(corp.BASE + "/documentos", error=str(e))
    if p:
        ya = valor("SELECT k.documento_id FROM iw_corp_contratos k JOIN iw_corp_documentos d ON d.id=k.documento_id "
                   "WHERE k.proforma_id=:p AND d.estado<>'anulado' ORDER BY d.id DESC LIMIT 1", p=p["id"])
        if ya:
            return corp._ir(f"{BASE}/{ya}")
        if p["estado"] != "aceptada":
            return corp._ir(f"{pf.BASE}/{p['id']}", error="Marca la proforma como Aceptada para crear el contrato")
        d = de_proforma(p)
    else:
        d = base_cliente(cid)
        k = contrato(int(ren["id"])) if ren else None
        if not formato and k and cn.es(k["d"]):  # se renueva en el mismo formato, salvo que elijan el otro
            formato = "normal"
        if ren:
            if k and not cn.es(k["d"]):
                d.update({x: k["d"].get(x) for x in ("sedes", "particulares", "moneda", "plazo", "tipo_dias") if k["d"].get(x) is not None})
            else:  # contrato antiguo registrado a mano: se conoce el monto y el plazo
                d.update(moneda=ren["moneda"], plazo=int(ren["meses"] or 0),
                         sedes=[{"sede": "SEDE PRINCIPAL", "direccion": d["dom_dir"], "dist": d["dom_dist"], "dep": d["dom_dep"], "plan": "INTERNET DEDICADO",
                                 "garantizado": "100%", "fijo": float(ren["monto"] or 0) * (1.18 if ren["igv"] else 1)}])
            if ren["empresa_id"]:
                d.update(_empresa(int(ren["empresa_id"])))
            for s in d["sedes"]:
                s["unico"] = 0
            d.update(operacion="renovacion", inicio=str(ren["vence"] or ""))
    d["sedes"] = d["sedes"] or [{"sede": "SEDE PRINCIPAL", "direccion": d["dom_dir"], "dist": d["dom_dist"], "dep": d["dom_dep"],
                                 "plan": "INTERNET DEDICADO", "garantizado": "100%"}]
    d["numero"] = _numero(date.today())
    if formato == "normal":
        return cn.formulario(request, cn.base(cid, d, bool(p), {"d": k["d"]} if ren and k else ren), cid, proforma=p, renovar=ren)
    return _form(request, d, cid, proforma=p, renovar=ren)


async def _guardar(request: Request, did: int):
    tablas()
    f = await request.form()
    d, op = _leer(f), corp._op(request)
    k = contrato(did) if did else None
    if did and (not k or k["estado"] != "por_firmar"):
        return corp._ir(f"{BASE}/{did}" if k else corp.BASE + "/documentos", error="Ese contrato ya no se puede editar")
    p = ren = None
    try:
        if k:
            cid = int(k["cliente_id"])
        else:
            cid, p, ren = _origen(request, corp._int(f.get("proforma")), corp._int(f.get("renovar")), corp._int(f.get("cliente")))
            if p and p["estado"] != "aceptada":
                raise ValueError("La proforma debe estar aceptada")
    except ValueError as e:
        return corp._ir(corp.BASE + "/documentos", error=str(e))
    if cn.es(k["d"]) if k else f.get("formato") == "normal":
        did, malo = cn.guardar(request, f, cid, did, p, ren)
        return malo or corp._ir(f"{BASE}/{did}", ok="Contrato guardado")
    d["numero"] = d["numero"] or _numero(corp._fecha(d["fecha"]))
    err = ""
    if not d["cli_razon"] or not d["cli_ruc"]:
        err = "Faltan la razón social o el RUC del cliente"
    elif not valor("SELECT id FROM iw_rrhh_empresas WHERE id=:e", e=d["empresa_id"]):
        err = "Elige la empresa de INVENTA que firma"
    elif not d["sedes"]:
        err = "Agrega al menos una sede con su plan"
    elif valor("SELECT id FROM iw_corp_documentos WHERE numero=:n AND tipo='contrato' AND id<>:i", n=d["numero"], i=did):
        err = f"Ya existe el contrato {d['numero']}; usa otro número"
    elif ren and not f.get("confirmo"):
        err = "Confirma con el cliente que sus datos y su representante legal siguen vigentes, y marca la casilla"
    if err:
        return _form(request, d, cid, did, p, ren, err)
    t, ini = plantilla(), corp._fecha(d["inicio"])
    doc = {"numero": d["numero"], "titulo": "Internet dedicado " + " + ".join(s["mbps"] + ("" if "bps" in s["mbps"] else " Mbps") for s in d["sedes"] if s["mbps"])[:170],
           "empresa_id": d["empresa_id"], "inicio": ini, "meses": d["plazo"], "vence": corp.sumar_meses(ini, d["plazo"]) if ini and d["plazo"] else None,
           "moneda": d["moneda"], "monto": round(sum(s["fijo"] for s in d["sedes"]), 2), "igv": 0, "plazo_instalacion": d["plazo_instalacion"]}
    ins = {"datos": json.dumps(d, ensure_ascii=False), "v": t["version"], "a": t["clausulas"], "b": t["condiciones"]}
    with engine.begin() as c:
        if did:
            c.execute(text("UPDATE iw_corp_documentos SET " + ", ".join(f"{x}=:{x}" for x in doc) + ", actualizado=NOW() WHERE id=:id"), {**doc, "id": did})
            c.execute(text("UPDATE iw_corp_contratos SET datos=:datos, plantilla_version=:v, clausulas=:a, condiciones=:b, actualizado=NOW() WHERE documento_id=:id"),
                      {**ins, "id": did})
        else:
            did = c.execute(text("INSERT INTO iw_corp_documentos (cliente_id, tipo, estado, padre_id, creado_por, " + ", ".join(doc) + ") VALUES (:c, 'contrato', "
                                 "'por_firmar', :pa, :op, " + ", ".join(":" + x for x in doc) + ")"),
                            {**doc, "c": cid, "pa": int(ren["id"]) if ren else 0, "op": op}).lastrowid
            c.execute(text("INSERT INTO iw_corp_contratos (documento_id, proforma_id, plantilla_version, datos, clausulas, condiciones) "
                           "VALUES (:id, :p, :v, :datos, :a, :b)"), {**ins, "id": did, "p": int(p["id"]) if p else 0})
            c.execute(text("INSERT INTO iw_corp_clientes (cliente_id, activo, responsable_id, empresa_id, creado_por) VALUES (:c, 1, :o, :e, :o) "
                           "ON DUPLICATE KEY UPDATE activo=1"), {"c": cid, "o": op, "e": d["empresa_id"]})
    corp._log(cid, op, f"Contrato {d['numero']} {'editado' if k else 'creado'}" + (f" desde la proforma {p['numero']}" if p else f", renueva {ren['numero']}" if ren else ""))
    return corp._ir(f"{BASE}/{did}", ok="Contrato guardado")


@r.post(BASE + "/nuevo")
async def crear(request: Request):
    return await _guardar(request, 0)


@r.get(BASE + "/{did:int}/editar", response_class=HTMLResponse)
def editar(request: Request, did: int):
    k = contrato(did)
    if not k:
        return corp._ir(corp.BASE + "/documentos", error="Contrato no encontrado")
    if k["estado"] != "por_firmar":
        return corp._ir(f"{BASE}/{did}", error="El contrato ya está firmado: para cambiarlo agrega una adenda o renuévalo")
    return (cn.formulario if cn.es(k["d"]) else _form)(request, {**k["d"], "numero": k["numero"]}, int(k["cliente_id"]), did)


@r.post(BASE + "/{did:int}/editar")
async def guardar(request: Request, did: int):
    return await _guardar(request, did)


# ---------------------------------------------------------------- ver y PDF
@r.get(BASE + "/{did:int}", response_class=HTMLResponse)
def ver(request: Request, did: int):
    k = contrato(did)
    if not k:
        return corp._ir(corp.BASE + "/documentos", error="Contrato no encontrado")
    doc = next((x for x in corp.documentos(int(k["cliente_id"])) if int(x["id"]) == did), {})
    arch = filas("SELECT * FROM iw_corp_doc_archivos WHERE documento_id=:d ORDER BY id", d=did)
    p = fila("SELECT id, numero FROM iw_corp_proformas WHERE id=:p", p=k["proforma_id"]) if k["proforma_id"] else None
    return _pagina(request, "contrato_ver.html", titulo=f"Contrato {k['numero']}", k=k, d=k["d"], doc=doc, archivos=arch, proforma=p, faltan=(cn if cn.es(k["d"]) else sys.modules[__name__]).faltan(k["d"]), normal=cn.es(k["d"]),
                   ed=corp.puede(request, "documentos/editar"), sim="US$" if k["d"].get("moneda") == "USD" else "S/", OPERACION=OPERACION)


@r.get(BASE + "/{did:int}/pdf")
def pdf(request: Request, did: int):
    k = contrato(did)
    if not k:
        return HTMLResponse("Contrato no encontrado", status_code=404)
    from .pdf import como_pdf
    if cn.es(k["d"]):
        return como_pdf(request, HTMLResponse(cn.render({**k["d"], "numero": k["numero"]}, k["clausulas"], int(k["cliente_id"]))), f"Contrato {k['numero']}")
    return como_pdf(request, HTMLResponse(render({**k["d"], "numero": k["numero"]}, k["clausulas"], k["condiciones"])), f"Contrato {k['numero']}")


@r.get(BASE + "/borrador/{pid:int}/pdf")
def borrador(request: Request, pid: int):
    """Cómo quedaría el contrato de una proforma, sin guardar nada (para mostrarlo junto con la cotización)."""
    tablas()
    p = fila("SELECT * FROM iw_corp_proformas WHERE id=:i", i=pid)
    if not pf._puede_ver(request, p) or not p["cliente_id"]:
        return HTMLResponse("Proforma no encontrada", status_code=404)
    from .pdf import como_pdf
    t = plantilla()
    return como_pdf(request, HTMLResponse(render({**de_proforma(dict(p)), "numero": "BORRADOR"}, t["clausulas"], t["condiciones"], True)),
                    f"Borrador de contrato {p['numero']}")


# ---------------------------------------------------------------- plantilla
@r.get(PLANTILLA, response_class=HTMLResponse)
def plantilla_pag(request: Request):
    t = plantilla()
    return _pagina(request, "contrato_plantilla.html", titulo="Plantilla de contrato", t=t, editar=corp.puede(request, "empresas/editar"),
                   variables=sorted(variables({})))


@r.get(PLANTILLA + "/pdf")
def plantilla_pdf(request: Request):
    """Modelo en blanco."""
    from .pdf import como_pdf
    t = plantilla()
    d = {**_empresa(int(valor("SELECT id FROM iw_rrhh_empresas WHERE activa=1 ORDER BY id LIMIT 1") or 0)), "sedes": [{}], "plazo": None}
    return como_pdf(request, HTMLResponse(render(d, t["clausulas"], t["condiciones"])), "Modelo de contrato")


@r.post(PLANTILLA)
async def plantilla_guardar(request: Request):
    t = plantilla()
    f = await request.form()
    a, b = str(f.get("clausulas") or "").replace("\r", "").strip(), str(f.get("condiciones") or "").replace("\r", "").strip()
    if f.get("accion") == "restaurar":
        a, b = _original("clausulas"), _original("condiciones")
    if len(a) < 200 or len(b) < 100:
        return corp._ir(PLANTILLA, error="El texto quedó casi vacío; no se guardó")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_corp_plantillas SET clausulas=:a, condiciones=:b, version=version+1, actualizado=NOW(), por=:o WHERE id=:i"),
                  {"a": a, "b": b, "o": corp._op(request), "i": t["id"]})
    corp._log(0, corp._op(request), "Plantilla de contrato corporativo " + ("restaurada" if f.get("accion") == "restaurar" else "editada"))
    return corp._ir(PLANTILLA, ok="Plantilla guardada. Los contratos ya creados conservan su texto")
