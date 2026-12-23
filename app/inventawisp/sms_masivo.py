"""Mensajería › Envío masivo por SMS y/o WhatsApp (como MikroWISP): promociones y avisos de caída de servicio.

Julio 20/12. Filtra clientes por estado, router, plan, zona y deuda; reemplaza datos del cliente en el texto y deja cada
SMS en la cola (smsmensajes, «pendiente») marcado con el lote en `adjunto` = «masivo:<lote>».
Si «Enviar la cola automáticamente» (Ajustes › SMS) está apagado, el lote se queda pendiente hasta que alguien pulse
«Enviar ahora» en la misma pantalla: así nada sale sin que una persona lo confirme.
Julio 20/12 noche: dos botones SMS | WhatsApp (los dos = sale por ambos). WhatsApp va por Chatwoot (proveedor 12) y
siempre espera «Enviar ahora»: la cola automática de WhatsApp (notificar.tick) no toma filas «masivo:».
"""
import json
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from . import crud
from .db import engine, fila, filas, valor

CANALES = {"sms": 3, "wa": 12}  # proveedor en smsmensajes

r = APIRouter()
BASE = "/mensajeria/masivo"
TAGS = {"nombre_cliente": "Nombre completo", "primer_nombre": "Primer nombre", "id_cliente": "Nº de cliente",
        "deuda": "Deuda (S/ 0.00)", "plan": "Plan", "router": "Router"}


def _ids(form, k):
    return [int(x) for x in form.getlist(k) if str(x).isdigit()]


def destinatarios(estado: str = "", routers=(), planes=(), zonas=(), deuda: str = "") -> list[dict]:
    cond, p = ["TRIM(COALESCE(u.movil,''))<>''"], {}
    if estado:
        cond.append("u.estado=:e"); p["e"] = estado
    if routers:
        cond.append(f"EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.nodo IN ({','.join(str(int(x)) for x in routers)}))")
    if planes:
        cond.append(f"EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.idperfil IN ({','.join(str(int(x)) for x in planes)}))")
    if zonas:
        cond.append(f"EXISTS (SELECT 1 FROM tblavisouser a WHERE a.cliente=u.id AND a.zona IN ({','.join(str(int(x)) for x in zonas)}))")
    deu = "(SELECT COALESCE(SUM(f.total),0) FROM facturas f WHERE f.idcliente=u.id AND f.estado='No pagado')"
    if deuda == "con":
        cond.append(f"{deu}>0")
    elif deuda == "sin":
        cond.append(f"{deu}=0")
    return filas(f"SELECT u.id, u.nombre, u.movil, {deu} deuda, "
                 "(SELECT p.plan FROM tblservicios s JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=u.id ORDER BY s.id LIMIT 1) plan, "
                 "(SELECT sv.nodo FROM tblservicios s JOIN server sv ON sv.id=s.nodo WHERE s.idcliente=u.id ORDER BY s.id LIMIT 1) router "
                 f"FROM usuarios u WHERE {' AND '.join(cond)} ORDER BY u.id", **p)


def texto_para(msg: str, u: dict) -> str:
    nombre = " ".join(w.capitalize() for w in str(u.get("nombre") or "").split())
    datos = {"nombre_cliente": nombre, "primer_nombre": nombre.split(" ")[0] if nombre else "", "id_cliente": u.get("id"),
             "deuda": f"S/ {Decimal(str(u.get('deuda') or 0)):.2f}", "plan": u.get("plan") or "", "router": u.get("router") or ""}
    for k, v in datos.items():
        msg = msg.replace("{" + k + "}", str(v if v is not None else ""))
    return msg


def _filtros(q) -> dict:
    g = q.getlist if hasattr(q, "getlist") else (lambda k: [])
    return {"estado": str(q.get("estado") or ""), "routers": [int(x) for x in g("router") if str(x).isdigit()],
            "planes": [int(x) for x in g("plan") if str(x).isdigit()], "zonas": [int(x) for x in g("zona") if str(x).isdigit()],
            "deuda": str(q.get("deuda") or "")}


def _lotes():
    return filas("SELECT SUBSTRING(adjunto, 8) lote, MIN(creado) fecha, COUNT(*) n, SUM(stado='pendiente') pendientes, "
                 "SUM(stado='enviado') enviados, SUM(stado='error') errores, MIN(mensaje) muestra, "
                 "SUM(proveedor=12) wa, SUM(proveedor<>12) sms FROM smsmensajes "
                 "WHERE adjunto LIKE 'masivo:%' GROUP BY adjunto ORDER BY MIN(id) DESC LIMIT 15")


@r.get(BASE)
def masivo(request: Request):
    from .ventas_campo import _pagina
    from . import sms
    from . import notificar
    g = sms._gateway()
    w = notificar.conf(notificar.WA_CLAVES)
    return _pagina(request, "sms_masivo.html", titulo="Envío masivo", tags=TAGS, wa_ok=w["wa_activo"] == "on",
                   routers=filas("SELECT id, nodo FROM server ORDER BY id"),
                   planes=filas("SELECT id, plan FROM perfiles WHERE COALESCE(is_disabled,0)=0 ORDER BY plan"),
                   zonas=filas("SELECT id, zona FROM zonas ORDER BY zona"), lotes=_lotes(), auto=sms.auto(),
                   gateway=(g or {}).get("nombre") or ("Gateway Genérico" if g else ""), limite=int((g or {}).get("limite") or 160))


@r.get(BASE + "/contar")
def contar(request: Request):
    f = _filtros(request.query_params)
    lst = destinatarios(f["estado"], f["routers"], f["planes"], f["zonas"], f["deuda"])
    msg = str(request.query_params.get("mensaje") or "")
    return JSONResponse({"n": len(lst), "ejemplo": texto_para(msg, lst[0]) if lst and msg else "",
                         "muestra": [{"id": int(x["id"]), "nombre": x["nombre"], "movil": x["movil"]} for x in lst[:8]]})


@r.post(BASE)
async def encolar(request: Request):
    from .ventas_campo import _ir
    from . import sms
    form = await request.form()
    msg = str(form.get("mensaje") or "").strip()
    if not msg:
        return _ir(BASE, error="Escribe el mensaje")
    canales = [c for c in CANALES if c in form.getlist("canal")]
    if not canales:
        return _ir(BASE, error="Marca SMS, WhatsApp o los dos")
    f = _filtros(form)
    lst = destinatarios(f["estado"], f["routers"], f["planes"], f["zonas"], f["deuda"])
    if not lst:
        return _ir(BASE, error="Ningún cliente con celular cumple el filtro")
    tpl = None
    if "wa" in canales and str(form.get("wa_tpl") or "").strip():
        nombre = "".join(ch for ch in str(form.get("wa_tpl")).strip().lower() if ch.isalnum() or ch == "_")[:120]
        tpl = {"tpl": nombre, "idioma": "".join(ch for ch in str(form.get("wa_idioma") or "es") if ch.isalnum() or ch == "_")[:10] or "es",
               "categoria": "MARKETING" if form.get("wa_categoria") == "MARKETING" else "UTILITY",
               "vars": [v for v in [x.strip() for x in str(form.get("wa_vars") or "").split(",")] if v][:10]}
    lote = datetime.now().strftime("%Y%m%d%H%M%S")
    op = int((getattr(request.state, "op", None) or {}).get("id") or 0)
    ahora = datetime.now()
    with engine.begin() as c:
        for u in lst:
            for canal in canales:
                arch = ""
                if canal == "wa" and tpl:
                    arch = json.dumps({"tpl": tpl["tpl"], "idioma": tpl["idioma"], "categoria": tpl["categoria"],
                                       "body": {str(i): " ".join((texto_para("{" + k + "}", u) if k in TAGS else k).split())[:300] or "-"
                                                for i, k in enumerate(tpl["vars"], 1)}},  # lo que no es un dato del cliente va tal cual
                                      ensure_ascii=False)
                c.execute(text("INSERT INTO smsmensajes (user, enviado, ndestino, stado, mensaje, proveedor, error, adjunto, creado, w, archivo) "
                               "VALUES (:u, :a, :n, 'pendiente', :m, :p, '', :l, :a, 0, :f)"),
                          {"u": u["id"], "a": ahora, "n": str(u["movil"]).split(",")[0].strip(), "m": texto_para(msg, u)[:1000],
                           "p": CANALES[canal], "l": f"masivo:{lote}", "f": arch})
    nom = " y ".join({"sms": "SMS", "wa": "WhatsApp"}[c] for c in canales)
    crud.log(0, op, f"Envío masivo por {nom}: lote {lote}, {len(lst)} clientes. Texto: {msg[:200]}")
    if sms.auto() and canales == ["sms"]:
        return _ir(BASE, ok=f"{len(lst)} SMS en cola (lote {lote}): salen solos en los próximos minutos")
    if sms.auto() and "sms" in canales:
        return _ir(BASE, ok=f"Lote {lote} para {len(lst)} clientes: los SMS salen solos; los WhatsApp quedan PENDIENTES hasta que pulses «Enviar ahora»")
    return _ir(BASE, ok=f"Lote {lote} para {len(lst)} clientes por {nom}, en cola como PENDIENTE. Revisa el lote abajo y pulsa «Enviar ahora» para mandarlos")


@r.post(BASE + "/{lote}/enviar")
def enviar_lote(request: Request, lote: str):
    """Manda ya los pendientes de un lote (la persona lo confirmó en pantalla)."""
    from .ventas_campo import _ir
    from . import sms
    import threading
    import time
    if not lote.isdigit():
        return _ir(BASE, error="Lote no válido")
    from . import notificar
    pend = filas("SELECT id, proveedor FROM smsmensajes WHERE adjunto=:l AND stado='pendiente' ORDER BY id", l=f"masivo:{lote}")
    if not pend:
        return _ir(BASE, error="Ese lote no tiene mensajes pendientes")
    g = sms._gateway()
    w = notificar.conf(notificar.WA_CLAVES)
    n_wa = sum(1 for x in pend if int(x["proveedor"]) == 12)
    n_sms = len(pend) - n_wa
    if n_sms and not g:
        return _ir(BASE, error="No hay gateway de SMS activo en Ajustes › Servidores SMS")
    if n_wa and w["wa_activo"] != "on":
        return _ir(BASE, error="WhatsApp no está activo: configúralo en Ajustes › Servidores SMS › Configuración WTP")
    if n_wa:
        arch = valor("SELECT archivo FROM smsmensajes WHERE adjunto=:l AND stado='pendiente' AND proveedor=12 LIMIT 1", l=f"masivo:{lote}") or ""
        espera = notificar.wa_tpl_espera(arch)
        if espera:
            return _ir(BASE, error=espera + ". El lote queda pendiente; mándalo cuando Meta la apruebe.")
    ids = [int(x["id"]) for x in pend]
    op = int((getattr(request.state, "op", None) or {}).get("id") or 0)
    crud.log(0, op, f"Envío masivo: lote {lote} enviado ahora ({n_sms} SMS, {n_wa} WhatsApp pendientes)")
    p_sms = max(0, int((g or {}).get("pausa") or 0))
    p_wa = max(1, int(w["wa_pausa"] or 0))  # pausa mínima de 1 s en WhatsApp

    def _go():
        sin_cupo = False
        for i in ids:
            m = fila("SELECT s.id, s.ndestino, s.mensaje, s.stado, s.proveedor, s.archivo, u.nombre FROM smsmensajes s "
                     "LEFT JOIN usuarios u ON u.id=s.user WHERE s.id=:i", i=i)
            if not m or m["stado"] != "pendiente":
                continue
            es_wa = int(m["proveedor"]) == 12
            if es_wa:
                if sin_cupo:
                    continue
                espera = 0
                while notificar.wa_auto_pendientes() and espera < 3600:  # primero salen los avisos de cobro del día
                    time.sleep(10)
                    espera += 10
                if not notificar.wa_permitido(m["ndestino"], reserva=notificar.wa_auto_pendientes()):
                    sin_cupo = True
                    with engine.begin() as c:
                        c.execute(text("UPDATE smsmensajes SET error=:e WHERE adjunto=:l AND proveedor=12 AND stado='pendiente'"),
                                  {"e": f"Sin cupo: tope diario de {notificar.wa_tope_dia()} números de WhatsApp. Vuelve a enviar el lote mañana.",
                                   "l": f"masivo:{lote}"})
                    continue
            try:
                ok, det = (notificar.enviar_wa(m["ndestino"], m["mensaje"], m["nombre"] or "", m["archivo"] or "", int(m["id"])) if es_wa
                           else sms.enviar(m["ndestino"], m["mensaje"], f"inventaisp-sms-{m['id']}"))
            except Exception as e:  # noqa: BLE001 - un mensaje fallido no detiene el lote
                ok, det = False, str(e)
            with engine.begin() as c:
                c.execute(text("UPDATE smsmensajes SET stado=:s, error=:e, enviado=NOW() WHERE id=:i"),
                          {"s": "enviado" if ok else "error", "e": "" if ok else str(det)[:500], "i": m["id"]})
            pausa = p_wa if es_wa else p_sms
            if pausa:
                time.sleep(pausa)

    threading.Thread(target=_go, daemon=True, name=f"sms-lote-{lote}").start()
    return _ir(BASE, ok=f"Enviando {len(ids)} mensajes del lote {lote}. Actualiza la página para ver el avance")


@r.post(BASE + "/{lote}/cancelar")
def cancelar_lote(request: Request, lote: str):
    from .ventas_campo import _ir
    if not lote.isdigit():
        return _ir(BASE, error="Lote no válido")
    with engine.begin() as c:
        n = c.execute(text("UPDATE smsmensajes SET stado='cancelado', error='Cancelado desde Envío masivo' WHERE adjunto=:l AND stado='pendiente'"),
                      {"l": f"masivo:{lote}"}).rowcount
    op = int((getattr(request.state, "op", None) or {}).get("id") or 0)
    crud.log(0, op, f"Envío masivo: lote {lote} cancelado ({n} pendientes)")
    return _ir(BASE, ok=f"Lote {lote} cancelado: {n} mensajes no se enviarán")
