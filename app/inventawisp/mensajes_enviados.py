"""Mensajeria › Mensajes enviados (Julio 24/12): filtros por fechas, canal, estado, tipo y envío; totales; «Por envío»
(cada tanda con entregados, leídos y fallados); lista paginada con el detalle de cada mensaje; Excel.

También el «Envío único» de un aviso (hoy: Nueva factura de los recibos emitidos un día): se arma, se prueba a un
celular/correo y solo sale a los clientes cuando la persona lo confirma. Queda como una tanda propia en «Por envío».
"""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import text

from . import crud
from . import notificar as nt
from .db import engine, fila, filas, valor

r = APIRouter()

CANALES = {"sms": ("SMS", "fa-solid fa-comment-sms", "#2f6fd6"), "wa": ("WhatsApp", "fa-brands fa-whatsapp", "#1f9d55"),
           "tg": ("Telegram", "fa-brands fa-telegram", "#229ed9")}
PROV = {"sms": 3, "wa": 12, "tg": 20}
ESTADOS = [("leido", "Leído", "#1e88e5"), ("entregado", "Entregado", "#43a047"), ("enviado", "Enviado", "#43a047"),
           ("pendiente", "Pendiente", "#e69a28"), ("espera", "En espera de Meta", "#8e6bbf"), ("fallo", "Falló", "#e05545"),
           ("cancelado", "Cancelado", "#7b8794")]
EST = {k: (n, c) for k, n, c in ESTADOS}
# estado normalizado de un mensaje de smsmensajes (s) con su estado de entrega de WhatsApp (e)
EST_SQL = ("CASE WHEN s.stado='cancelado' THEN 'cancelado' "
           "WHEN s.stado IN ('pendiente','enviando') AND s.error LIKE 'Esperando aprobaci%' THEN 'espera' "
           "WHEN s.stado IN ('pendiente','enviando') THEN 'pendiente' "
           "WHEN s.proveedor=12 AND e.estado='read' THEN 'leido' "
           "WHEN s.proveedor=12 AND e.estado='delivered' THEN 'entregado' "
           "WHEN s.proveedor=12 AND e.estado='failed' THEN 'fallo' "
           "WHEN LOWER(s.stado) IN ('enviado','ok','success','sent','1') THEN 'enviado' ELSE 'fallo' END")
EST_MAIL = ("CASE WHEN m.estado='enviado' THEN 'enviado' WHEN m.estado='rebotado' THEN 'rebote' WHEN m.estado='pendiente' THEN 'pendiente' "
            "WHEN m.estado IN ('cancelado','no enviado') THEN 'cancelado' ELSE 'fallo' END")


def _tipos() -> list[tuple[str, str]]:
    return ([("auto:" + t[0], t[1]) for t in nt.TIPOS] + [("masivo", "Envío masivo"), ("alerta", "Alertas de router"),
                                                            ("prueba", "Prueba"), ("manual", "Manual / sistema")])


def _nombre_tipo(adj: str) -> str:
    nombres = {t[0]: t[1] for t in nt.TIPOS} | {t[0]: t[1] for t in nt.ALERTAS}
    adj = adj or ""
    if adj.startswith("auto:"):
        return nombres.get(adj[5:], adj[5:])
    if adj.startswith("alerta:"):
        return "Alerta: " + nombres.get(adj[7:], adj[7:])
    if adj.startswith("masivo:"):
        return "Envío masivo"
    return "Prueba" if adj == "prueba" else "Manual / sistema"


def _filtros(q) -> dict:
    hoy = date.today()
    f = {"desde": q.get("desde") or hoy.replace(day=1).isoformat(), "hasta": q.get("hasta") or hoy.isoformat(),
         "canal": [c for c in q.getlist("canal") if c in CANALES] if hasattr(q, "getlist") else [],
         "estado": q.get("estado") or "", "tipo": q.get("tipo") or "", "envio": q.get("envio") or "", "ver": q.get("ver") or ""}
    if not f["canal"]:
        f["canal"] = list(CANALES)
    if f["ver"] == "fallidos":  # enlace antiguo «ver los que fallaron»
        f.update(canal=["wa"], estado="fallo")
    return f


def _envio_cond(envio: str, p: dict, canal_mail: bool = False) -> str:
    """Condición SQL para una tanda: t:<id> (envío único), a:<tipo>:<fecha> (avisos automáticos de un día), m:<lote> (masivo)."""
    canales = "('correo')" if canal_mail else "('sms','wa','telegram')"
    col = "m.id" if canal_mail else "s.id"
    if envio.startswith("t:") and envio[2:].isdigit():
        p["tanda"] = int(envio[2:])
        return f"{col} IN (SELECT cola_id FROM iw_msg_envios WHERE tanda=:tanda AND canal IN {canales})"
    if envio.startswith("a:") and envio.count(":") == 2:
        _, tipo, dia = envio.split(":")
        p.update(etipo=tipo, edia=dia)
        return (f"{col} IN (SELECT cola_id FROM iw_msg_envios WHERE tanda=0 AND tipo=:etipo AND DATE(fecha)=:edia AND canal IN {canales})")
    if envio.startswith("m:") and not canal_mail:
        p["lote"] = "masivo:" + envio[2:]
        return "s.adjunto=:lote"
    return "1=0"


def _where(f: dict) -> tuple[str, dict]:
    p = {"d": f["desde"] + " 00:00:00", "h": f["hasta"] + " 23:59:59"}
    w = ["s.creado BETWEEN :d AND :h", "s.proveedor IN (" + ",".join(str(PROV[c]) for c in f["canal"]) + ")"]
    if f["estado"] in EST:
        w.append(f"({EST_SQL})=:est")
        p["est"] = f["estado"]
    t = f["tipo"]
    if t.startswith("auto:"):
        w.append("s.adjunto=:tipo")
        p["tipo"] = t
    elif t == "masivo":
        w.append("s.adjunto LIKE 'masivo:%'")
    elif t == "alerta":
        w.append("s.adjunto LIKE 'alerta:%'")
    elif t == "prueba":
        w.append("s.adjunto='prueba'")
    elif t == "manual":
        w.append("(COALESCE(s.adjunto,'')='' OR (s.adjunto NOT LIKE 'auto:%' AND s.adjunto NOT LIKE 'masivo:%' "
                 "AND s.adjunto NOT LIKE 'alerta:%' AND s.adjunto<>'prueba'))")
    if f["envio"]:
        w.append(_envio_cond(f["envio"], p))
    return " AND ".join(w), p


FROM = "FROM smsmensajes s LEFT JOIN iw_msg_wa_estado e ON e.cola_id=s.id LEFT JOIN usuarios u ON u.id=s.user "


def _detalle(x: dict) -> str:
    est = x["est"]
    cuando = x.get("actualizado")
    hora = cuando.strftime("%d/%m %H:%M") if hasattr(cuando, "strftime") else ""
    if est in ("leido", "entregado") and hora:
        return f"{EST[est][0]} {hora}"
    if est in ("fallo", "cancelado", "espera", "pendiente") and (x.get("error") or x.get("wa_error")):
        return (x.get("wa_error") or x.get("error") or "")[:200]
    return x.get("error") or ""


def _tandas(f: dict) -> list[dict]:
    """«Por envío»: cada tanda del rango con sus totales por canal."""
    p = {"d": f["desde"] + " 00:00:00", "h": f["hasta"] + " 23:59:59"}
    nombres = {t[0]: t[1] for t in nt.TIPOS}
    out = []
    # avisos (automáticos por día, o envío único) por canal móvil
    for x in filas(f"SELECT IF(i.tanda>0, CONCAT('t:', i.tanda), CONCAT('a:', i.tipo, ':', DATE(i.fecha))) clave, MIN(i.fecha) fecha, "
                   f"i.tipo, i.tanda, i.canal, COUNT(*) total, SUM(({EST_SQL}) IN ('entregado','leido')) ent, SUM(({EST_SQL})='leido') leidos, "
                   f"SUM(({EST_SQL}) IN ('pendiente','espera')) pend, SUM(({EST_SQL})='fallo') fallos, SUM(({EST_SQL})='enviado') env "
                   "FROM iw_msg_envios i JOIN smsmensajes s ON s.id=i.cola_id LEFT JOIN iw_msg_wa_estado e ON e.cola_id=s.id "
                   "WHERE i.canal IN ('sms','wa','telegram') AND i.cola_id>0 AND i.fecha BETWEEN :d AND :h "
                   "GROUP BY clave, i.tipo, i.tanda, i.canal", **p):
        out.append({**x, "canal_n": {"sms": "SMS", "wa": "WhatsApp", "telegram": "Telegram"}[x["canal"]]})
    for x in filas(f"SELECT IF(i.tanda>0, CONCAT('t:', i.tanda), CONCAT('a:', i.tipo, ':', DATE(i.fecha))) clave, MIN(i.fecha) fecha, "
                   f"i.tipo, i.tanda, 'correo' canal, COUNT(*) total, SUM(({EST_MAIL})='enviado') ent, 0 leidos, "
                   f"SUM(({EST_MAIL})='pendiente') pend, SUM(({EST_MAIL}) IN ('fallo','rebote')) fallos, 0 env "
                   "FROM iw_msg_envios i JOIN mail m ON m.id=i.cola_id WHERE i.canal='correo' AND i.cola_id>0 AND i.fecha BETWEEN :d AND :h "
                   "GROUP BY clave, i.tipo, i.tanda", **p):
        out.append({**x, "canal_n": "Correo"})
    tn = {int(t["id"]): t["nombre"] for t in filas("SELECT id, nombre FROM iw_msg_tandas")}
    for x in out:
        x["nombre"] = tn.get(int(x["tanda"] or 0)) or nombres.get(x["tipo"], x["tipo"])
        x["unico"] = int(x["tanda"] or 0) > 0
    # envío masivo (por lote)
    for x in filas(f"SELECT CONCAT('m:', SUBSTRING(s.adjunto, 8)) clave, MIN(s.creado) fecha, s.proveedor, COUNT(*) total, "
                   f"SUM(({EST_SQL}) IN ('entregado','leido')) ent, SUM(({EST_SQL})='leido') leidos, "
                   f"SUM(({EST_SQL}) IN ('pendiente','espera')) pend, SUM(({EST_SQL})='fallo') fallos, SUM(({EST_SQL})='enviado') env "
                   f"{FROM}WHERE s.adjunto LIKE 'masivo:%' AND s.creado BETWEEN :d AND :h GROUP BY clave, s.proveedor", **p):
        canal = {12: "wa", 20: "telegram"}.get(int(x["proveedor"] or 0), "sms")
        out.append({**x, "canal": canal, "canal_n": {"sms": "SMS", "wa": "WhatsApp", "telegram": "Telegram"}[canal],
                    "nombre": "Envío masivo", "unico": False})
    for x in out:
        x["total"] = int(x["total"] or 0)
        for k in ("ent", "leidos", "pend", "fallos", "env"):
            x[k] = int(x[k] or 0)
        if x["canal"] in ("sms", "telegram"):  # sin confirmación de entrega: lo aceptado por el gateway cuenta como entregado
            x["ent"] += x["env"]
            x["sin_lectura"] = True
        x["ver"] = ("/correos?" if x["canal"] == "correo" else "/mensajeria/enviados?") + urlencode(
            {"envio": x["clave"], "desde": f["desde"], "hasta": f["hasta"]})
    out.sort(key=lambda x: (x["fecha"] or datetime.min), reverse=True)
    return out[:40]


def _lista(f: dict, desde: int, n: int) -> tuple[list, int, dict]:
    w, p = _where(f)
    tot = fila(f"SELECT COUNT(*) total, SUM(({EST_SQL}) IN ('entregado','leido') OR (s.proveedor<>12 AND ({EST_SQL})='enviado')) ent, "
               f"SUM(({EST_SQL})='leido') leidos, SUM(({EST_SQL}) IN ('pendiente','espera')) pend, SUM(({EST_SQL})='fallo') fallos, "
               f"SUM(({EST_SQL})='cancelado') canc {FROM}WHERE {w}", **p) or {}
    lista = filas(f"SELECT s.id, s.user cliente_id, u.nombre cliente, s.creado fecha, s.ndestino, s.proveedor, s.adjunto, s.mensaje, "
                  f"s.error, e.error wa_error, e.actualizado, ({EST_SQL}) est {FROM}WHERE {w} ORDER BY s.id DESC LIMIT :n OFFSET :o",
                  **p, n=n, o=desde)
    for x in lista:
        canal = {12: "wa", 20: "tg"}.get(int(x["proveedor"] or 0), "sms")
        x.update(canal=canal, canal_n=CANALES[canal][0], tipo=_nombre_tipo(x["adjunto"]), est_n=EST[x["est"]][0].upper(),
                 est_c=EST[x["est"]][1], detalle=_detalle(x))
    t = {k: int(tot.get(k) or 0) for k in ("total", "ent", "leidos", "pend", "fallos", "canc")}
    return lista, t["total"], t


@r.get("/mensajeria/enviados")
def enviados(request: Request, pag: int = 1):
    nt.tablas()
    f = _filtros(request.query_params)
    pag = max(1, pag)
    lista, total, t = _lista(f, (pag - 1) * 50, 50)
    tandas = _tandas(f)
    q = [(k, v) for k, v in request.query_params.multi_items() if k != "pag"]
    from .main import pagina
    return pagina(request, "mensajes_enviados.html", titulo="Mensajes enviados", f=f, lista=lista, total=total, t=t, tandas=tandas,
                  pag=pag, paginas=max(1, (total + 49) // 50), qs=urlencode(q), canales=CANALES, estados=ESTADOS, tipos=_tipos(),
                  ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""),
                  envio_n=next((x["nombre"] + " · " + x["fecha"].strftime("%d/%m %H:%M") for x in tandas if x["clave"] == f["envio"]), f["envio"]))


@r.get("/mensajeria/enviados/excel")
def enviados_excel(request: Request):
    from .exportar import xlsx_bytes
    f = _filtros(request.query_params)
    lista, _, _ = _lista(f, 0, 20000)
    cols = ["ID", "Cliente", "Fecha", "Nº destino", "Estado", "Canal", "Tipo de mensaje", "Detalle", "Mensaje"]
    rows = [[x["id"], x["cliente"] or "", x["fecha"].strftime("%d/%m/%Y %H:%M") if hasattr(x["fecha"], "strftime") else x["fecha"],
             x["ndestino"], x["est_n"], x["canal_n"], x["tipo"], x["detalle"], x["mensaje"]] for x in lista]
    return Response(xlsx_bytes("Mensajes enviados", cols, rows), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=Mensajes-enviados-{f['desde']}-{f['hasta']}.xlsx"})


# ---------------------------------------------------------------- envío único de un aviso (Julio 24/12)
def _candidatos(dia: str) -> dict:
    """Recibos emitidos ese día para el aviso «Nueva factura»: los que salen, los que se excluyen y por qué, y por qué canal."""
    rg = nt.reglas()["factura"]
    base = filas("SELECT f.id fid, f.idcliente cid, f.total, f.estado, u.nombre, u.movil, u.correo, a.tipoaviso, a.tiporecordatorio, "
                 "a.id_telegram FROM facturas f JOIN usuarios u ON u.id=f.idcliente LEFT JOIN tblavisouser a ON a.cliente=u.id "
                 "WHERE f.tipo=2 AND DATE(f.emitido)=:d ORDER BY f.id", d=dia)
    avisados = {(int(x["ref"]), x["canal"]) for x in filas("SELECT ref, canal FROM iw_msg_envios WHERE tipo='factura' AND ref REGEXP '^[0-9]+$' "
                                                          "AND CAST(ref AS UNSIGNED) IN (SELECT id FROM facturas WHERE tipo=2 AND DATE(emitido)=:d)", d=dia)}
    res = {"recibos": len(base), "cero": 0, "pagados": 0, "salen": [], "canal": {"wa": 0, "sms": 0, "correo": 0, "telegram": 0},
           "sin_dato": {"wa": 0, "sms": 0, "correo": 0, "telegram": 0}, "ya": 0, "ningun": 0, "regla": rg}
    for x in base:
        if float(x["total"] or 0) <= 0:
            res["cero"] += 1
            continue
        if (x["estado"] or "").lower() in ("pagado", "anulado"):
            res["pagados"] += 1
            continue
        can = nt.canales_para("factura", x, rg)
        if not can:
            res["ningun"] += 1
            continue
        algo = False
        for k in can:
            if (int(x["fid"]), k) in avisados:
                res["ya"] += 1
                continue
            dest = {"sms": x["movil"], "wa": x["movil"], "correo": x["correo"] if "@" in (x["correo"] or "") else "",
                    "telegram": str(int(x["id_telegram"] or 0) or "")}[k]
            if not (dest or "").strip():
                res["sin_dato"][k] += 1
                continue
            res["canal"][k] += 1
            algo = True
        if algo:
            res["salen"].append(x)
    return res


@r.get("/mensajeria/envio-unico")
def envio_unico(request: Request, fecha: str = ""):
    nt.tablas()
    dia = fecha or str(valor("SELECT DATE(MAX(emitido)) FROM facturas WHERE tipo=2") or date.today())
    c = _candidatos(str(dia))
    tanda = fila("SELECT * FROM iw_msg_tandas WHERE tipo='factura' AND nombre LIKE :n ORDER BY id DESC LIMIT 1",
                 n=f"%{datetime.strptime(str(dia), '%Y-%m-%d').strftime('%d/%m/%Y')}%")
    w = nt.conf(nt.WA_CLAVES)
    from . import envio_correo
    from .main import pagina
    return pagina(request, "envio_unico.html", titulo="Envío único · Nueva factura", dia=str(dia), c=c, tanda=tanda,
                  wa_on=w["wa_activo"] == "on", correo_on=envio_correo.activo(), tope=nt.wa_tope_dia(), usados=nt.wa_numeros_24h(),
                  ejemplo=c["salen"][0] if c["salen"] else None, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""))


@r.post("/mensajeria/envio-unico/prueba")
async def envio_unico_prueba(request: Request):
    """Manda el aviso de un recibo de ejemplo SOLO al celular y correo que se escriben (no al cliente)."""
    fm = await request.form()
    dia = str(fm.get("fecha") or "")
    movil = "".join(ch for ch in str(fm.get("movil") or "") if ch.isdigit())[-9:]
    correo = str(fm.get("correo") or "").strip()
    volver = lambda **k: RedirectResponse(f"/mensajeria/envio-unico?fecha={quote(dia)}&" + urlencode(k), status_code=303)  # noqa: E731
    if movil and len(movil) != 9:
        return volver(error="Celular no válido (9 dígitos)")
    if correo and "@" not in correo:
        return volver(error="Correo no válido")
    if not movil and not correo:
        return volver(error="Escribe un celular o un correo para la prueba")
    c = _candidatos(dia)
    if not c["salen"]:
        return volver(error="No hay recibos para armar la prueba")
    x = c["salen"][0]
    res = nt.notificar("factura", int(x["cid"]), int(x["fid"]), forzar=True, prueba={"movil": movil, "correo": correo})
    crud.log(0, int((getattr(request.state, "op", None) or {}).get("id") or 0),
             f"Envío único Nueva factura {dia}: prueba a {movil or '-'} / {correo or '-'} con el recibo {x['fid']} ({res})")
    hechos = [{"wa": "WhatsApp", "sms": "SMS", "correo": "correo"}[k] for k, v in res.items() if isinstance(v, int)]
    if not hechos:
        return volver(error=f"No se armó la prueba: {res}")
    return volver(ok=f"Prueba en cola por {', '.join(hechos)} con el recibo N° {x['fid']} de {x['nombre']}. "
                     "Sale en menos de un minuto; mírala en Mensajes enviados (tipo Prueba) y en Clientes › Correos.")


def _lanzar(tanda: int, lista: list):
    def _go():
        for x in lista:
            try:
                nt.notificar("factura", int(x["cid"]), int(x["fid"]), forzar=True, tanda=tanda)
            except Exception:  # noqa: BLE001
                pass
    threading.Thread(target=_go, daemon=True).start()


@r.post("/mensajeria/envio-unico/enviar")
async def envio_unico_enviar(request: Request):
    """Encola el aviso «Nueva factura» a los clientes de los recibos de ese día (sale por la cola, con sus topes)."""
    fm = await request.form()
    dia = str(fm.get("fecha") or "")
    c = _candidatos(dia)
    if not c["salen"]:
        return RedirectResponse(f"/mensajeria/envio-unico?fecha={quote(dia)}&error=" + quote("No queda nadie por avisar"), status_code=303)
    if str(fm.get("confirma") or "").strip() != str(len(c["salen"])):
        return RedirectResponse(f"/mensajeria/envio-unico?fecha={quote(dia)}&error=" + quote("Escribe la cantidad de clientes para confirmar"),
                                status_code=303)
    op = int((getattr(request.state, "op", None) or {}).get("id") or 0)
    nombre = f"Nueva factura · recibos del {datetime.strptime(dia, '%Y-%m-%d'):%d/%m/%Y}"
    with engine.begin() as cx:
        tid = cx.execute(text("INSERT INTO iw_msg_tandas (nombre, tipo, creado, por, total) VALUES (:n, 'factura', NOW(), :p, :t)"),
                         {"n": nombre, "p": op, "t": len(c["salen"])}).lastrowid
    _lanzar(int(tid), c["salen"])
    crud.log(0, op, f"Envío único «{nombre}»: {len(c['salen'])} cliente(s) en cola ({c['canal']})")
    return RedirectResponse("/mensajeria/enviados?" + urlencode({"envio": f"t:{tid}", "desde": date.today().isoformat(),
                                                                  "ok": f"{len(c['salen'])} avisos en cola: salen solos respetando los topes"}),
                            status_code=303)
