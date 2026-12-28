"""Contrato normal (Internet fijo postpago) hecho desde Corporativo (Julio 22/12).

Al crear un contrato en Corporativo se elige entre el contrato marco (contratos.py) y este, el impreso de siempre
(contrato_inventa.py, plantilla en Ajustes › Plantillas). Se llena solo con el cliente y su servicio, o con la proforma,
y se guarda igual que el marco: iw_corp_documentos + iw_corp_contratos, con datos["formato"]="normal" y su propio texto."""
import html as _h
import json
from datetime import date

from sqlalchemy import text

from . import contrato_inventa as ci, corporativo as corp
from .db import engine, fila, filas, valor

ALTAS = {"nuevo": "Nuevo servicio", "migracion": "Migración", "titularidad": "Cambio de titularidad", "": "Ninguno (renovación)"}
CAMPOS = {"cli_razon": 180, "cli_ruc": 15, "cli_telefono": 60, "con_correo": 150, "rep1_nombre": 120, "rep1_dni": 20, "rep1_cargo": 80,
          "dom_dir": 200, "direccion": 250, "plan": 120, "promo": 20, "promo_det": 160, "cuotas": 3}


def es(d: dict | None) -> bool:
    return bool(d) and d.get("formato") == "normal"


def servicios(cid: int) -> list[dict]:
    """Servicios de internet del cliente, listos para llenar el formulario al elegir uno."""
    out = []
    for x in filas("SELECT id FROM tblservicios WHERE idcliente=:c AND tiposervicio='internet' ORDER BY id", c=cid):
        v = {k: _h.unescape(str(t)) for k, t in ci.datos(cid, {}, int(x["id"])).items()}
        out.append({"id": int(x["id"]), "plan": v["plan_contrato"], "bajada": v["velocidad_bajada"], "subida": v["velocidad_subida"], "precio": v["costo_plan"],
                    "promo": v["costo_promocion"], "promo_det": v["detalle_promocion"], "direccion": v["direccion_instalacion"], "cable": 1 if v["marca_internet_cable"] == ci._SI else 0})
    return out


def base(cid: int, d: dict, proforma: bool, ren: dict | None = None) -> dict:
    """Datos de partida: los comunes ya vienen en d (cliente, representante, empresa); aquí van los del servicio."""
    u = fila("SELECT correo FROM usuarios WHERE id=:c", c=cid) or {}
    d = {**d, "formato": "normal", "alta": "nuevo", "con_correo": d.get("con_correo") or d.get("rep1_correo") or u.get("correo") or "", "servicio_id": 0,
         "contado": 0, "financiado": 0, "cuotas": "", "filtro": ""}
    if not proforma:
        d["plazo"] = 6  # la permanencia que dice el impreso
    ant = (ren or {}).get("d")
    if es(ant):
        d.update({k: ant.get(k) for k in ("servicio_id", "plan", "bajada", "subida", "precio", "promo", "promo_det", "direccion", "cable", "filtro", "plazo")})
    elif proforma and d.get("sedes"):
        s = d["sedes"][0]
        mb = str(s.get("mbps") or "")
        n = "".join(ch for ch in mb if ch.isdigit() or ch == ".")
        n = f"{float(n) * 1000:g}" if n.replace(".", "", 1).isdigit() and "gbps" in mb.lower() else n
        d.update(plan=f"Internet {n} Mbps" if n else s.get("plan") or "", bajada=n, subida=n, precio=s.get("fijo") or 0, direccion=s.get("direccion") or d["dom_dir"],
                 contado=s.get("unico") or 0, cable=0, promo="", promo_det="")
    else:
        ss = servicios(cid)
        if ss:
            d.update({k: v for k, v in ss[0].items() if k != "id"}, servicio_id=ss[0]["id"])
        else:
            d.update(plan="", bajada="", subida="", precio="", promo="", promo_det="", direccion=d.get("dom_dir") or "", cable=0)
    if ren:
        d["alta"] = ""
    return d


def leer(f) -> dict:
    from .contratos import OPERACION, _empresa
    n = lambda k: round(max(0.0, corp._num(f.get(k) or 0)), 2)  # noqa: E731
    d = {k: corp._txt(f.get(k), m) for k, m in CAMPOS.items()}
    eid = corp._int(f.get("empresa_id"))
    d.update(_empresa(eid), empresa_id=eid, formato="normal", numero=corp._txt(f.get("numero"), 40), fecha=str(corp._fecha(f.get("fecha")) or date.today()),
             inicio=str(corp._fecha(f.get("inicio")) or ""), moneda="PEN", plazo=max(0, min(corp._int(f.get("plazo")), 120)), plazo_instalacion=15,
             operacion=f.get("operacion") if f.get("operacion") in OPERACION else "nuevo", alta=f.get("alta") if f.get("alta") in ALTAS else "nuevo",
             servicio_id=corp._int(f.get("servicio_id")), bajada=n("bajada") or "", subida=n("subida") or "", precio=n("precio"), contado=n("contado"),
             financiado=n("financiado"), cable=1 if f.get("cable") == "1" else 0, filtro=f.get("filtro") if f.get("filtro") in ("si", "no") else "")
    d["sedes"] = [{"sede": "SERVICIO", "direccion": d["direccion"], "plan": d["plan"], "mbps": f"{d['bajada']:g}" if d["bajada"] else "",
                   "garantizado": "70%", "fijo": d["precio"], "unico": d["contado"] or d["financiado"]}]
    return d


def faltan(d: dict) -> list[str]:
    out = [t for k, t in (("con_correo", "correo"), ("cli_telefono", "teléfono"), ("direccion", "dirección de instalación"), ("plan", "plan"),
                          ("bajada", "velocidad"), ("precio", "precio mensual")) if not d.get(k)]
    if len(str(d.get("cli_ruc") or "")) == 11 and str(d["cli_ruc"]).startswith("20"):
        out += [t for k, t in (("rep1_nombre", "representante legal"), ("rep1_dni", "DNI del representante")) if not d.get(k)]
    return out


def texto() -> str:
    """El texto vigente de la plantilla: cada contrato guarda su copia."""
    return valor("SELECT html FROM formatos WHERE id=:i", i=ci.asegurar_plantilla()) or ci.PLANTILLA


def render(d: dict, plantilla: str, cid: int) -> str:
    from .plantillas import render as rellenar
    e = lambda k: _h.escape(str(d.get(k) or ""))  # noqa: E731
    si = lambda x: ci._SI if x else ci._NO  # noqa: E731
    plata = lambda k: f"{float(d[k]):.2f}" if d.get(k) else ""  # noqa: E731
    f = corp._fecha(d.get("fecha"))
    v = ci.datos(cid, {})
    v.update(nombre_cliente=e("cli_razon"), documento_cliente=_h.escape(ci._doc(d.get("cli_ruc"))), cedula_cliente=e("cli_ruc"), codigo_cliente=e("cli_ruc"), correo_cliente=e("con_correo"),
             telefono_cliente=e("cli_telefono"), direccion_instalacion=e("direccion"), direccion_facturacion=e("dom_dir"), plan_contrato=e("plan"),
             costo_plan=plata("precio"), costo_promocion=e("promo"), detalle_promocion=e("promo_det"), marca_nuevo=si(d.get("alta") == "nuevo"), marca_migracion=si(d.get("alta") == "migracion"),
             marca_titularidad=si(d.get("alta") == "titularidad"), marca_internet=si(not d.get("cable")), marca_internet_cable=si(d.get("cable")),
             representante_cliente=e("rep1_nombre") + (f" ({e('rep1_cargo')})" if d.get("rep1_nombre") and d.get("rep1_cargo") else ""),
             documento_representante=_h.escape(ci._doc(d.get("rep1_dni"))), marca_contado=si(d.get("contado")), marca_financiado=si(d.get("financiado")),
             instalacion_contado=plata("contado"), instalacion_financiado=plata("financiado"), instalacion_cuotas=e("cuotas"),
             condicion_instalacion=ci.condicion_instalacion(float(d.get("contado") or 0) + float(d.get("financiado") or 0)),
             marca_filtro_si=si(d.get("filtro") == "si"), marca_filtro_no=si(d.get("filtro") == "no"), fecha_contrato=f"{f:%d/%m/%Y}" if f else "",
             contrato_empresa=e("emp_razon"), contrato_empresa_domicilio=e("emp_domicilio"), contrato_empresa_ruc=e("emp_ruc"),
             **ci.fila_velocidad(d.get("bajada"), d.get("subida")))
    return (f"<html><head><meta charset='utf-8'><title>Contrato {e('numero')}</title></head><body>{rellenar(plantilla, v)}</body></html>")


def formulario(request, d: dict, cid: int, did: int = 0, proforma=None, renovar=None, error: str = ""):
    from .contratos import _empresa
    emps = [{"id": int(e["id"]), "nombre": corp._nombre_emp(e), "domicilio": _empresa(int(e["id"])).get("emp_domicilio")} for e in corp.empresas()]
    n_prof = valor("SELECT COUNT(*) FROM iw_corp_proforma_items WHERE proforma_id=:p AND clase='mensual'", p=proforma["id"]) if proforma else 0
    return corp._pagina(request, "contrato_normal_form.html", titulo=(f"Contrato {d.get('numero')}" if did else "Nuevo contrato"), d=d, cid=cid, did=did,
                        proforma=proforma, renovar=renovar, err=error, faltan=faltan(d) if did else [], emps=emps, ALTAS=ALTAS, servs=servicios(cid),
                        PLAZOS=(6, 12, 18, 24), n_prof=int(n_prof or 0))


def guardar(request, f, cid: int, did: int, p, ren):
    """Crea o actualiza; devuelve (id, None) o (0, respuesta con el formulario y su error)."""
    from .contratos import _numero
    d, op = leer(f), corp._op(request)
    d["numero"] = d["numero"] or _numero(corp._fecha(d["fecha"]))
    err = ""
    if not d["cli_razon"] or not d["cli_ruc"]:
        err = "Faltan el nombre o el documento del cliente"
    elif not valor("SELECT id FROM iw_rrhh_empresas WHERE id=:e", e=d["empresa_id"]):
        err = "Elige la empresa de INVENTA"
    elif not d["plan"] or not d["bajada"] or not d["subida"] or not d["precio"]:
        err = "Completa el plan, la velocidad de bajada y de subida, y el precio mensual"
    elif d["servicio_id"] and not valor("SELECT id FROM tblservicios WHERE id=:s AND idcliente=:c", s=d["servicio_id"], c=cid):
        err = "Ese servicio no es de este cliente"
    elif valor("SELECT id FROM iw_corp_documentos WHERE numero=:n AND tipo='contrato' AND id<>:i", n=d["numero"], i=did):
        err = f"Ya existe el contrato {d['numero']}; usa otro número"
    elif ren and not f.get("confirmo"):
        err = "Confirma con el cliente que sus datos siguen vigentes y marca la casilla"
    if err:
        return 0, formulario(request, d, cid, did, p, ren, err)
    ini = corp._fecha(d["inicio"])
    doc = {"numero": d["numero"], "titulo": f"{'Internet + Cable' if d['cable'] else 'Internet fijo'} {d['bajada']:g} Mbps", "empresa_id": d["empresa_id"], "inicio": ini,
           "meses": d["plazo"], "vence": corp.sumar_meses(ini, d["plazo"]) if ini and d["plazo"] else None, "moneda": "PEN", "monto": d["precio"], "igv": 0,
           "plazo_instalacion": 15}
    ins = {"datos": json.dumps(d, ensure_ascii=False), "a": texto()}
    nuevo = not did
    with engine.begin() as c:
        if did:
            c.execute(text("UPDATE iw_corp_documentos SET " + ", ".join(f"{x}=:{x}" for x in doc) + ", actualizado=NOW() WHERE id=:id"), {**doc, "id": did})
            c.execute(text("UPDATE iw_corp_contratos SET datos=:datos, clausulas=:a, actualizado=NOW() WHERE documento_id=:id"), {**ins, "id": did})
        else:
            did = c.execute(text("INSERT INTO iw_corp_documentos (cliente_id, tipo, estado, padre_id, creado_por, " + ", ".join(doc) + ") VALUES (:c, 'contrato', "
                                 "'por_firmar', :pa, :op, " + ", ".join(":" + x for x in doc) + ")"),
                            {**doc, "c": cid, "pa": int(ren["id"]) if ren else 0, "op": op}).lastrowid
            c.execute(text("INSERT INTO iw_corp_contratos (documento_id, proforma_id, plantilla_version, datos, clausulas, condiciones) VALUES (:id, :p, 0, :datos, :a, '')"),
                      {**ins, "id": did, "p": int(p["id"]) if p else 0})
            c.execute(text("INSERT INTO iw_corp_clientes (cliente_id, activo, responsable_id, empresa_id, creado_por) VALUES (:c, 1, :o, :e, :o) "
                           "ON DUPLICATE KEY UPDATE activo=1"), {"c": cid, "o": op, "e": d["empresa_id"]})
        c.execute(text("DELETE FROM iw_corp_doc_servicios WHERE documento_id=:d"), {"d": did})
        if d["servicio_id"]:
            c.execute(text("INSERT INTO iw_corp_doc_servicios (documento_id, servicio_id) VALUES (:d, :s)"), {"d": did, "s": d["servicio_id"]})
    corp._log(cid, op, f"Contrato normal {d['numero']} {'creado' if nuevo else 'editado'}" + (f" desde la proforma {p['numero']}" if p else ""))
    return did, None
