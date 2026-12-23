"""Contrato de prestación del servicio de acceso a Internet fijo postpago (hojas 1 y 2), como el impreso de Inventa.

Julio 18/12: la plantilla queda en Ajustes › Plantillas › Contrato («CONTRATO INVENTA FIJO POSTPAGO») y se llena sola con
los datos que hoy se escriben a mano: abonado (nombre, documento, correo, celular, dirección), código de cliente, plan,
precio y promoción (salen del nombre del plan, p. ej. «Promo TV_500Mbps_45_202509_60_202603»), tipo de alta (nuevo,
migración, cambio de titularidad) e Internet o Internet + Cable. Lo que se decide en la visita (representante legal,
filtro de páginas, firmas) queda en blanco para llenarlo en el papel. El costo de instalación es el de la preventa (Julio 23/12);
en las ventas anteriores, que no lo tienen, sale Contado S/ 0.00.

Dónde se usa:
  Venta de campo  botón «Contrato» en la venta: se imprime con los datos de la venta (antes de crear el cliente ya sale;
                  cuando el operador asigna recursos sale además el código de cliente). No guarda nada.
  Cliente         Documentos › Nuevo Contrato con esta plantilla: queda guardado en la ficha del cliente.
"""
import html
import re
from datetime import datetime

from sqlalchemy import text

from . import crud
from .db import engine, fila, valor

NOMBRE = "CONTRATO INVENTA FIJO POSTPAGO"
_PLAN = re.compile(r"^\s*(promo|fijo)?\s*(tv)?[_ ]*(\d+)\s*mbps_(\d+(?:\.\d+)?)(?:_(\d{6}))?(?:_(\d+(?:\.\d+)?)_(\d{6}))?", re.I)
EMPRESA = ("Inventa Telecomunicaciones E.I.R.L.", "Av. Antenor Orrego Nº 637 La Victoria - Chiclayo", "20538955061")
_SI = '<span class="ck on">X</span>'
_NO = '<span class="ck"></span>'


def plan_partes(nombre: str, costo=None) -> dict:
    """«Promo TV_500Mbps_45_202509_60_202603» → TV, 500 Mbps, promoción S/ 45 y precio del plan S/ 60."""
    m = _PLAN.match(nombre or "")
    tv = bool(re.search(r"\btv\b|tv_|duo|cable", nombre or "", re.I))
    if not m:  # «Porta Duo TV_500Mbps_75_2meses_50%», «Internet 300Mbps_50», «400 Mbps - 110 Soles»
        mb = re.search(r"(\d+)\s*mbps", nombre or "", re.I)
        return {"tv": tv, "mbps": mb.group(1) if mb else "", "plan": float(costo or 0), "promo": None}  # la promoción sale de promocion()
    promo = (m.group(1) or "").lower() == "promo"
    primero = float(m.group(4))
    despues = float(m.group(6)) if m.group(6) else None
    hasta = re.search(r"_(20\d{4})$", nombre or "")  # «…_60_202603»: desde marzo de 2026 ya rige el precio normal
    if promo and hasta and hasta.group(1) <= f"{datetime.now():%Y%m}":
        return {"tv": tv or bool(m.group(2)), "mbps": m.group(3), "plan": float(costo or 0) or despues or primero, "promo": None}
    if promo:
        return {"tv": tv or bool(m.group(2)), "mbps": m.group(3), "plan": despues or primero, "promo": primero}
    return {"tv": tv or bool(m.group(2)), "mbps": m.group(3), "plan": primero, "promo": None}


def plan_tv(perfil: int, nombre: str) -> bool:
    """«Incluye TV» del plan (Servicios › Internet, Julio 22/12). Si el plan aún no se guardó con ese interruptor, se reconoce por el nombre."""
    from . import provision
    provision.tabla_plan()
    x = valor("SELECT con_tv FROM iw_plan_extra WHERE perfil_id=:p", p=perfil) if perfil else None
    return bool(plan_partes(nombre)["tv"]) if x is None else bool(int(x))


def velocidades(velocidad: str, mbps: str = "") -> tuple[str, str]:
    """(bajada, subida) en Mbps. perfiles.velocidad viene como «subida/bajada» en K; si falta, la del nombre del plan."""
    v = []
    for x in (velocidad or "").split("/")[:2]:
        m = re.match(r"\s*(\d+(?:\.\d+)?)\s*([kKmMgG]?)", x)
        n = float(m.group(1)) * {"k": 0.001, "m": 1, "g": 1000}.get(m.group(2).lower(), 0.000001) if m else 0
        v.append(f"{n:g}" if n else "")
    if len(v) == 2 and all(v):
        return v[1], v[0]
    return mbps or "", mbps or ""


def fila_velocidad(bajada, subida) -> dict:
    """Única fila de la tabla «¿Qué incluye tu plan?»: la del servicio contratado, con el 70 % garantizado."""
    def par(x):
        try:
            n = float(str(x).replace(",", "."))
        except ValueError:
            return "", ""
        return (f"{n:g}", f"{n * 0.7:g}") if n > 0 else ("", "")
    (b, bm), (s, sm) = par(bajada), par(subida)
    return {"velocidad_bajada": b, "velocidad_bajada_min": bm, "velocidad_subida": s, "velocidad_subida_min": sm}


def promocion(s: dict | None, v: dict, perfil: int, costo, de_venta: bool) -> tuple[str, str]:
    """(precio al mes con promoción, detalle) según Servicios › Promociones, que es lo que de verdad se cobra (Julio 22/12).

    Con servicio: la promoción que tiene asignada. Venta aún sin servicio: la del plan vendido, que se le asignará al instalar."""
    from decimal import Decimal

    from . import promociones as pr
    pr.tablas()
    costo = Decimal(str(costo or 0))
    if s:
        x = fila("SELECT * FROM iw_servicio_promo WHERE servicio_id=:s", s=int(s["id"]))
        if x and not de_venta and not pr.estado(x)["vigente"]:
            x = None  # contrato hecho desde la ficha con la promoción ya terminada
    else:
        dia = v["creado"].date() if isinstance(v.get("creado"), datetime) else datetime.now().date()
        x = fila("SELECT * FROM iw_promociones WHERE idperfil=:p AND es_plan=1 AND activo=1 AND (vigente_hasta IS NULL OR vigente_hasta>=:d) "
                 "ORDER BY id DESC LIMIT 1", p=perfil, d=dia) if perfil else None
    d = pr.descuento(x, costo) if x else Decimal(0)
    if d <= 0:
        return "", ""
    n = int(x["meses"])
    que = f"{Decimal(x['valor']):.0f}% de descuento" if x["tipo"] == "porcentaje" else f"S/ {costo - d:.2f} al mes" if x["tipo"] == "precio" else f"S/ {d:.2f} de descuento al mes"
    return f"{costo - d:.2f}", f"{que} {'el primer mes' if n == 1 else f'los primeros {n} meses'}; después, S/ {costo:.2f} al mes."


def condicion_instalacion(monto) -> str:
    """Texto de «Detalle de la instalación»: gratis, o con el monto si es mayor que 0; en ese caso los
    6 meses de permanencia solo libran de la penalidad, no del costo (Julio 23/12). Sigue «siempre que el Cliente mantenga el Servicio…»."""
    return f"con un costo de S/ {float(monto):.2f}. No se cobrará penalidad" if float(monto or 0) > 0 else "sin costo"


def _doc(numero: str) -> str:
    n = (numero or "").strip()
    if not n:
        return ""
    return f"RUC {n}" if len(n) == 11 and n.isdigit() else (f"DNI {n}" if len(n) == 8 and n.isdigit() else f"C.E. {n}")


def datos(cid: int = 0, venta: dict | None = None, servicio_id: int = 0) -> dict:
    """Variables de la plantilla: del cliente si existe, si no de la venta."""
    e = html.escape
    u = fila("SELECT id, nombre, cedula, correo, telefono, movil, direccion_principal FROM usuarios WHERE id=:i", i=cid) if cid else None
    q = ("SELECT s.id, s.idperfil, s.costo, s.direccion, COALESCE(p.plan, s.descripcion) plan, p.velocidad FROM tblservicios s "
         "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:c AND s.tiposervicio='internet' ")
    if venta:
        # Julio 22/12 (venta 3365): el contrato de una venta lleva el plan y el precio de ESA venta. Se toma su propio servicio si ya se creó;
        # nunca otro que el cliente ya tenía. Solo las ventas antiguas, sin plan ni servicio guardados, usan el del cliente.
        v, vs, vp = venta, int(venta.get("servicio_id") or 0), int(venta.get("perfil_id") or 0)
        s = fila(q + "AND s.id=:s", c=cid, s=vs) if cid and vs else None
        if s and vp and venta.get("tipo") == "migracion" and venta.get("estado") != "instalada" and int(s["idperfil"] or 0) != vp:
            s = None  # migración aún sin aplicar: manda el plan nuevo
        if not s and not vp and cid:
            s = fila(q + "ORDER BY s.id LIMIT 1", c=cid)
    else:
        s = fila(q + "ORDER BY s.id=:s DESC, s.id LIMIT 1", c=cid, s=servicio_id) if cid else None
        v = (fila("SELECT * FROM iw_erp_ventas WHERE cliente_id=:c AND (servicio_id=:s OR (servicio_id=0 AND tipo<>'adicional')) "
                  "ORDER BY servicio_id=:s DESC, id DESC LIMIT 1", c=cid, s=int((s or {}).get("id") or 0)) if venta is None and cid else None) or {}
    plan_v = fila("SELECT plan, costo, velocidad FROM perfiles WHERE id=:i", i=int(v.get("perfil_id") or 0)) if v.get("perfil_id") else None
    nombre_plan = (s or {}).get("plan") or (plan_v or {}).get("plan") or ""
    costo = (s or {}).get("costo") or v.get("precio") or (plan_v or {}).get("costo") or 0
    pp = plan_partes(nombre_plan, costo)
    baj, sub = velocidades((s or {}).get("velocidad") or ("" if s else (plan_v or {}).get("velocidad")) or "", pp["mbps"])
    promo, promo_det = promocion(s, v, int(v.get("perfil_id") or 0), pp["plan"], bool(venta)) if cid or v else ("", "")
    if not promo and pp["promo"] is not None:
        promo = f"{pp['promo']:.2f}"
    tipo = (v.get("tipo") or "").lower()
    pid = int((s or {}).get("idperfil") or (0 if s else v.get("perfil_id")) or 0)
    tv = plan_tv(pid, nombre_plan) if nombre_plan else tipo == "duo"
    tel = ", ".join(x for x in dict.fromkeys(t.strip() for t in ((u or {}).get("movil") or "", (u or {}).get("telefono") or "",
                                                                  v.get("celular") or "", v.get("celular2") or "") if t and t.strip()))
    # Julio 23/12: solo la dirección; la referencia es para el técnico y no va en el contrato
    dir_inst = ((s or {}).get("direccion") or v.get("direccion") or (u or {}).get("direccion_principal") or "").strip()
    ahora = datetime.now()
    plan_txt = (f"{'Internet + Cable' if tv else 'Internet'} {baj} Mbps" if baj else nombre_plan)
    if promo:
        plan_txt += " (promoción)"
    # Julio 23/12: sin el dato, Contado S/ 0.00 en todos. None solo para el contrato normal de Corporativo, que pone el de su formulario
    ci = None if venta == {} else v.get("costo_instalacion") or 0
    return {
        "nombre_cliente": e((u or {}).get("nombre") or v.get("nombre") or ""),
        "documento_cliente": e(_doc((u or {}).get("cedula") or v.get("dni") or "")),
        "cedula_cliente": e((u or {}).get("cedula") or v.get("dni") or ""),
        "correo_cliente": e(((u or {}).get("correo") or v.get("correo") or "").replace(",", ", ")),
        "telefono_cliente": e(tel),
        "direccion_instalacion": e(dir_inst),
        "direccion_facturacion": e(((u or {}).get("direccion_principal") or v.get("direccion") or "").strip()),
        "codigo_cliente": e((u or {}).get("cedula") or v.get("dni") or ""),  # Julio 22/12: el código del cliente es su DNI / RUC
        "plan_contrato": e(plan_txt),
        "costo_plan": f"{pp['plan']:.2f}" if pp["plan"] else "",
        "costo_promocion": promo, "detalle_promocion": e(promo_det),
        **fila_velocidad(baj, sub),
        "contrato_empresa": EMPRESA[0], "contrato_empresa_domicilio": EMPRESA[1], "contrato_empresa_ruc": EMPRESA[2],
        "representante_cliente": "", "documento_representante": "", "marca_contado": _NO if ci is None else _SI, "marca_financiado": _NO,
        "instalacion_contado": "" if ci is None else f"{float(ci):.2f}",
        "condicion_instalacion": condicion_instalacion(ci),
        "instalacion_financiado": "", "instalacion_cuotas": "", "marca_filtro_si": _NO, "marca_filtro_no": _NO,
        "marca_nuevo": _SI if tipo not in ("migracion", "titularidad") else _NO,
        "marca_migracion": _SI if tipo == "migracion" else _NO,
        "marca_titularidad": _SI if tipo == "titularidad" else _NO,
        "marca_internet": _NO if tv else _SI,
        "marca_internet_cable": _SI if tv else _NO,
        "venta_numero": str(v.get("id") or ""),
        "fecha_contrato": ahora.strftime("%d/%m/%Y"),
        "hora_contrato": ahora.strftime("%H:%M:%S"),
    }


# Lo que cambió en la plantilla (Julio 22/12): se aplica también a la guardada en Ajustes › Plantillas, tramo por tramo, sin tocar lo que ustedes editaron.
_CAMBIOS = [
    ('<tr><td>400</td><td>280</td><td>400</td><td>280</td></tr><tr><td>500</td><td>350</td><td>500</td><td>350</td></tr>\n<tr><td>800</td><td>560</td><td>800</td><td>560</td></tr><tr><td>1000</td><td>700</td><td>1000</td><td>700</td></tr></table>',
     '<tr><td>{velocidad_bajada}&nbsp;</td><td>{velocidad_bajada_min}</td><td>{velocidad_subida}</td><td>{velocidad_subida_min}</td></tr></table>'),
    ('<b>INVENTA</b> (Inventa Telecomunicaciones E.I.R.L.) con domicilio en Av. Antenor Orrego Nº 637 La Victoria - Chiclayo y RUC N° 20538955061 se',
     '<b>INVENTA</b> ({contrato_empresa}) con domicilio en {contrato_empresa_domicilio} y RUC N° {contrato_empresa_ruc} se'),
    ('Representante legal o apoderado:<span class="v"></span>',
     'Representante legal o apoderado:<span class="v">{representante_cliente}</span>'),
    ('del representante legal o apoderado:<span class="v"></span>',
     'del representante legal o apoderado:<span class="v">{documento_representante}</span>'),
    ('<span class="ck"></span> Contado S/<span class="lin" style="min-width:70px"></span><br><span class="ck"></span> Financiado: S/<span class="lin" style="min-width:70px"></span> en <span class="lin" style="min-width:25px"></span> cuotas.',
     '{marca_contado} Contado S/<span class="lin" style="min-width:70px">{instalacion_contado}</span><br>{marca_financiado} Financiado: S/<span class="lin" style="min-width:70px">{instalacion_financiado}</span> en <span class="lin" style="min-width:25px">{instalacion_cuotas}</span> cuotas.'),
    ('<b>Si</b><span class="ck"></span> &nbsp; &nbsp; <b>No</b><span class="ck"></span>',
     '<b>Si</b>{marca_filtro_si} &nbsp; &nbsp; <b>No</b>{marca_filtro_no}'),
    ('Costo Promoción S/. <span class="lin" style="min-width:150px">{costo_promocion}</span>',
     'Costo Promoción S/. <span class="lin" style="min-width:70px">{costo_promocion}</span> <span style="font-size:.88em">{detalle_promocion}</span>'),
    ('Se realizará sin costo siempre que', 'Se realizará {condicion_instalacion} siempre que'),
]


def asegurar_plantilla() -> int:
    """Crea la plantilla una sola vez (si alguien la edita en Ajustes › Plantillas, se respeta lo editado)."""
    pid = valor("SELECT id FROM formatos WHERE tipoaviso='contrato' AND asuntofactura=:n ORDER BY id LIMIT 1", n=NOMBRE)
    if pid:
        h = h0 = valor("SELECT html FROM formatos WHERE id=:i", i=pid) or ""
        for a, b in _CAMBIOS:
            h = h.replace(a, b)
        if h != h0:
            with engine.begin() as c:
                c.execute(text("UPDATE formatos SET html=:h WHERE id=:i"), {"h": h, "i": pid})
        return int(pid)
    d = crud.completar("formatos", {"html": PLANTILLA, "tipoaviso": "contrato", "asuntofactura": NOMBRE, "tamano": "A4",
                                    "posicion": "", "descripcion": "Contrato de Internet fijo postpago (hojas 1 y 2), como el impreso"})
    with engine.begin() as c:
        cols = ", ".join(d)
        r = c.execute(text(f"INSERT INTO formatos ({cols}) VALUES ({', '.join(':' + k for k in d)})"), d)
        return int(r.lastrowid)


def documento(cid: int = 0, venta: dict | None = None, plantilla_id: int = 0) -> str:
    from .plantillas import render
    pid = plantilla_id or asegurar_plantilla()
    h = valor("SELECT html FROM formatos WHERE id=:i", i=pid) or PLANTILLA
    return render(h, datos(cid, venta))


PLANTILLA = r"""<style>
@page{size:A4;margin:9mm 10mm}
.ki{font-family:Calibri,'Segoe UI',Arial,sans-serif;font-size:11.4px;color:#222;line-height:1.36}
.ki .hoja{page-break-after:always;break-after:page}.ki .fila{display:flex;gap:16px}
.ki .hoja:last-child{page-break-after:auto;break-after:auto}
.ki .col{flex:1;min-width:0}
.ki .cab{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px}
.ki .ban{background:#2e3d8f;color:#fff;font-weight:800;font-size:13px;padding:7px 40px 7px 14px;line-height:1.25;
 clip-path:polygon(0 0,100% 0,92% 100%,0 100%);width:56%}
.ki .logo{height:52px}
.ki .sec{display:inline-block;background:#a9b8de;color:#1d2a66;font-weight:700;font-size:11px;padding:4px 22px 4px 16px;border-radius:12px;margin:10px 0 6px}
.ki p{margin:0 0 6px;text-align:justify}
.ki .cmp{margin:0 0 7px}
.ki .cmp .v{display:block;border-bottom:1px solid #444;min-height:15px;padding:1px 2px;font-weight:600;color:#0b2a8a}
.ki .lin{display:inline-block;border-bottom:1px solid #444;min-width:90px;padding:0 4px;font-weight:600;color:#0b2a8a}
.ki .ck{display:inline-block;width:11px;height:11px;border:1.3px solid #222;vertical-align:-2px;text-align:center;font-size:9px;line-height:11px;font-weight:800;color:#0b2a8a;margin:0 3px}
.ki ul{margin:0 0 6px;padding-left:15px}.ki li{margin-bottom:3px;text-align:justify}
.ki table.vel{width:100%;border-collapse:collapse;text-align:center;margin:6px 0}
.ki table.vel th{background:#2e3d8f;color:#fff;border:1px solid #fff;padding:3px;font-size:11px}
.ki table.vel th.s{background:#6e82c7}
.ki table.vel td{border:1px solid #2e3d8f;font-weight:700;font-size:12px;padding:1px;background:#c9d3ee}
.ki table.com{width:100%;border-collapse:collapse;border:2px solid #222;font-weight:700;font-size:12px}
.ki table.com td{padding:2px 6px;border-bottom:1px solid #fff}.ki table.com tr:nth-child(even) td{background:#c9d3ee}
.ki .firmas{display:flex;justify-content:space-around;margin-top:70px;text-align:center;font-weight:700}
.ki .firmas div{width:42%;border-top:1px solid #222;padding-top:3px}
.ki .fh{display:flex;justify-content:space-around;margin-top:16px;font-weight:700}
.ki .fh small{display:block;font-weight:700;text-align:center}
</style>
<div class="ki">
<div class="hoja">
<div class="cab"><div class="ban">&#10095; CONTRATO DE PRESTACIÓN DEL SERVICIO<br>DE ACCESO A INTERNET FIJO POSTPAGO</div><img class="logo" src="/logo/factura" alt="inventa"></div>
<div class="fila"><div class="col">
<div class="sec">1. ¿QUÉ ESTÁS CONTRATANDO?</div>
<p style="font-size:12.5px"><b>INVENTA</b> ({contrato_empresa}) con domicilio en {contrato_empresa_domicilio} y RUC N° {contrato_empresa_ruc} se compromete a prestarte el servicio de acceso a Internet fijo postpago (en adelante <b>EL SERVICIO</b>).</p>
<div class="sec">2. DATOS DEL ABONADO</div>
<div class="cmp">Nombre / Razón social:<span class="v">{nombre_cliente}</span></div>
<div class="cmp">Tipo y número de documento de identificación:<span class="v">{documento_cliente}</span></div>
<div class="cmp">Representante legal o apoderado:<span class="v">{representante_cliente}</span></div>
<div class="cmp">Tipo y número de documento de identificación del representante legal o apoderado:<span class="v">{documento_representante}</span></div>
<div class="cmp">Correo para recibir comunicaciones y recibos:<span class="v">{correo_cliente}</span></div>
<div class="cmp">Número de contacto:<span class="v">{telefono_cliente}</span></div>
<div class="cmp">Dirección de instalación:<span class="v">{direccion_instalacion}</span></div>
<div class="cmp">Dirección de facturación:<span class="v">{direccion_facturacion}</span></div>
<div class="sec">3. SERVICIO CONTRATADO</div>
<div class="cmp"><b>Código de cliente:</b> <span class="lin" style="min-width:200px">{codigo_cliente}</span></div>
<div class="cmp"><b>Nombre del Plan tarifario:</b> <span class="lin" style="min-width:170px">{plan_contrato}</span></div>
<div class="cmp"><b>Nuevo servicio</b>{marca_nuevo} &nbsp;<b>Migración</b>{marca_migracion} &nbsp;<b>Cambio de titularidad</b>{marca_titularidad}</div>
<div class="sec">4. ¿QUÉ DEBES SABER DE TU PLAN?</div>
<div class="cmp">Plan contratado S/. <span class="lin">{costo_plan}</span> Renta fija Mensual</div>
<div class="cmp">Costo Promoción S/. <span class="lin" style="min-width:70px">{costo_promocion}</span> <span style="font-size:.88em">{detalle_promocion}</span></div>
<div class="cmp">El pago se realiza por <b>mes vencido.</b></div>
<div class="cmp"><b>INTERNET</b>{marca_internet} &nbsp; &nbsp; &nbsp; &nbsp; <b>INTERNET + CABLE</b>{marca_internet_cable}</div>
<div class="cmp">Costo de reconexión por falta de pago: <b>S/ 10.00</b><br>Fecha de suspensión: <b>03 de cada mes</b><br>¿Existe plazo de permanencia?<br><b>Sí, 6 meses.</b></div>
<div class="cmp"><b>Costo de instalación:</b><br>{marca_contado} Contado S/<span class="lin" style="min-width:70px">{instalacion_contado}</span><br>{marca_financiado} Financiado: S/<span class="lin" style="min-width:70px">{instalacion_financiado}</span> en <span class="lin" style="min-width:25px">{instalacion_cuotas}</span> cuotas.</div>
<p>Todos los precios incluyen IGV.</p>
</div><div class="col">
<p><b>Detalle de la instalación:</b></p>
<p>Al momento de la instalación en caso de no presentes observaciones, deberás suscribir el acta de instalación respectiva, brindando tu conformidad e iniciándose la facturación de <b>EL SERVICIO.</b><br>Se realizará {condicion_instalacion} siempre que el Cliente mantenga el Servicio por un plazo de al menos (6) meses. Caso contrario, el Cliente deberá abonar el monto de S/. 350.00 Todos los precios incluyen IGV</p>
<div class="sec">5. ¿QUÉ INCLUYE TU PLAN?</div>
<p>La velocidad mínima es el 70% de la velocidad máxima, deberás medir tu velocidad con cable Ethernet.</p>
<table class="vel"><tr><th colspan="2">Bajada<br>(Descarga) Mbps</th><th colspan="2">Subida<br>(Carga) Mbps</th></tr>
<tr><th class="s">Máxima</th><th class="s">Mínima Garantizada</th><th class="s">Máxima</th><th class="s">Mínima Garantizada</th></tr>
<tr><td>{velocidad_bajada}&nbsp;</td><td>{velocidad_bajada_min}</td><td>{velocidad_subida}</td><td>{velocidad_subida_min}</td></tr></table>
<ul><li>Velocidad contratada es simétrica (la misma para la subida y la bajada).</li>
<li>El Ancho de banda mínimo asegurado debe ser medida mediante cable Ethernet.</li>
<li>La velocidad de transmisión y acceso estará en función a la capacidad, correcta configuración y funcionalidades del equipo terminal del cliente, así como a la capacidad y contingencias de los proveedores de las redes nacional e internacionales (para el acceso a Internet). INVENTA no se responsabiliza por el no funcionamiento o retraso propio de los accesos a los servidores WEB, WAP o Internet.</li>
<li>En la contratación, Inventa brindará la funcionalidad de conectarte a internet de manera inalámbrica (WIFI) dependiendo del equipo.</li>
<li>EQUIPOS. -<br>Los Equipos te serán entregados en Comodato, debiendo proceder a la devolución de los mismos una vez concluido el presente Contrato, sin más deterioro que el uso normal del mismo. La devolución la deberá realizar en los Centros de Atención al Cliente indicados en inventa.pe/centros-atención</li>
<li>Para más información de tus promociones ver: <u>https://inventa.pe/promociones</u></li>
<li>reparación del servicio, así como el retiro de los equipos</li>
<li>Debes conservar los equipos que instale INVENTA sin más desgaste que el uso normal, sin realizar, cambios, reubicaciones o disponer de los bienes y/o infraestructura de propiedad de INVENTA. Para cualquier cambio o reubicación comunícate con INVENTA.</li>
<li>Recuerda que asumes el pago de los daños ó pérdidas que ocasiones en los equipos y/o infraestructura de propiedad INVENTA instalada en tu domicilio y la no devolución de los mismo genera un costo de s/ 120</li></ul>
</div></div></div>
<div class="hoja"><div class="fila"><div class="col">
<div class="sec">6. DERECHOS Y OBLIGACIONES</div>
<ul><li>En la sección "Información, abonados y usuarios de la página web (www.inventa.pe) encontraras información sobre tus derechos, el procedimiento de reclamo, casos de uso indebido, indicadores de calidad de la empresa y otros.</li>
<li>Eres responsable por el uso de <b>EL SERVICIO,</b> no puedes comercializar, ni revender a otro tu servicio, ni usarlo indebidamente</li>
<li>Si se detecta que empleas <b>EL SERVICIO</b> para fines ilícitos o presentaste información falsa, <b>INVENTA</b> podrá suspender <b>EL SERVICIO</b> y/o terminar este contrato. <b>INVENTA</b> podrá deshabilitar las conexiones adicionales indebidas o requerir la contratación de estas.</li>
<li>Debes permitir al personal de <b>INVENTA</b> el ingreso a tu domicilio para la instalación, verificación o reparación de <b>INVENTA</b>. así como el retiro de los equipos.</li>
<li>Debes conservar los equipos que instale <b>INVENTA</b> sin más desgaste que el uso normal, sin realizar, cambios, reubicaciones o disponer de los bienes y/o infraestructura de propiedad de <b>INVENTA</b>. Para cualquier cambio o reubicación, comunícate con <b>INVENTA.</b><br>Recuerda que asumes el pago de los daños o pérdidas que ocasiones a los equipos y/o infraestructura de propiedad de <b>INVENTA</b> instalada en tu domicilio.</li></ul>
<div class="sec">7. MODIFICACIÓN DEL CONTRATO</div>
<ul><li><b>INVENTA</b> sólo podrá modificar este contrato por:<br>a) aumento o reducción de tarifas; b) aumento de beneficios como datos, velocidad y/u otros servicios adicionales y equipos adquiridos, de ser el caso.</li>
<li>Previo el aumento de tarifas <b>INVENTA</b> te remitirá una comunicación (carta, SMS, audio u otros).</li>
<li>Por el aumento de tarifas, podrás solicitar la terminación de este contrato sin pago de penalidades, ni cobros similares, aún en caso te encuentres dentro del plazo forzoso.</li></ul>
<div class="sec">8. BAJA DEL SERVICIO</div>
<p>Si deseas dar por terminado este contrato, puedes solicitarlo a <b>INVENTA</b> y la baja se ejecutará en un plazo máximo de 5 días hábiles. También podrás indicar la fecha en la cual requieres la ejecución de la baja, con un mes de anticipación.</p>
<div class="sec">9. BLOQUEO DE PÁGINAS WEB</div>
<p>¿Deseas contar con un filtro para bloquear páginas web con contenido pornográfico u otras de contenido violento?</p>
<p><b>Si</b>{marca_filtro_si} &nbsp; &nbsp; <b>No</b>{marca_filtro_no}</p>
<p>Tarifa adicional: S/ <span class="lin" style="min-width:120px"></span></p>
<div class="sec">10.- USO DE DATOS PERSONALES</div>
<p><b>INVENTA</b> realiza el tratamiento de tus datos personales para la ejecución y prestación de <b>EL SERVICIO.</b></p>
<p>Para ello debe informarte sobre las condiciones para el tratamiento de tus datos personales y debe solicitar tu consentimiento para enviarte información comercial, publicidad u otra finalidad.</p>
</div><div class="col">
<div class="sec">11. INSTALACIÓN DEL SERVICIO</div>
<ul><li>En caso EL SERVICIO requiera de instalación, se realiza en el plazo máximo de 15 días hábiles desde la contratación, previa coordinación contigo.</li>
<li>De no realizarse la instalación el día y hora pactados con la empresa por problemas ajenos a ella, se establecerá un nuevo plazo de 15 días.</li>
<li>Si no se logra instalar EL SERVICIO en el plazo antes indicado, el contrato queda terminado, sin ninguna obligación de su parte. La empresa le devolverá cualquier importe pagado previamente en un plazo máximo de 30 días hábiles.</li></ul>
<div class="sec">12. RECIBO Y PAGO DEL SERVICIO</div>
<ul><li>Tu recibo incluye la facturación del cargo fijo según tu plan tarifario contratado.</li>
<li>Tus recibos serán enviados mensualmente al correo electrónico indicado en el numeral 2, salvo que solicites se remita de manera física a tu domicilio.</li>
<li>Debes efectuar los pagos o cargos que correspondan por la prestación de <b>EL SERVICIO</b>, hasta la fecha de vencimiento indicada en el recibo.</li>
<li><b>Fecha de pago del 25 al 30/31 de cada mes.</b></li>
<li>En el primer recibo, se podrá incluir el monto proporcional de los días que usaste <b>EL SERVICIO</b> desde la fecha de instalación hasta el cierre de tu primer ciclo de facturación.</li>
<li>Si no pagaras a tiempo tu recibo o realizas un pago parcial a <b>INVENTA</b> podría cobrar interés y tu servicio será suspendido en cuyo caso podrás pagar un cargo de reconexión.</li></ul>
<div class="sec">13. COMUNÍCATE CON LA EMPRESA</div>
<table class="com"><tr><td>Canal telefónico</td><td>: 0800 80383 anexo 1 y 4</td></tr><tr><td>Página Web</td><td>: www.inventa.pe</td></tr>
<tr><td colspan="2">Correo: informes@inventatelecom.com</td></tr><tr><td>WhatsApp</td><td>: 938111457</td></tr></table>
<div class="sec">14. ACEPTACIÓN DEL CONTRATO</div>
<p>La aceptación de este contrato se realizará con la firma manuscrita del presente documento.</p>
<div class="firmas"><div>INVENTA</div><div>EL CLIENTE</div></div>
<div class="fh"><span>Fecha: <span class="lin" style="min-width:80px">{fecha_contrato}</span><small>(dd/mm/aaaa)</small></span><span>Hora: <span class="lin" style="min-width:70px"></span><small>(hh/mm/ss)</small></span></div>
</div></div></div>
</div>"""
