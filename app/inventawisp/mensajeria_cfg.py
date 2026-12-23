"""Mensajeria › Configuración de mensajes (Julio, 20/12): qué aviso sale por SMS, WhatsApp, correo o Telegram
según lo que el cliente tiene elegido en su ficha. El motor está en notificar.py."""
from __future__ import annotations

import json
import re
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import envio_correo
from . import notificar as nt
from .db import engine, fila, filas

r = APIRouter()

# avisos que aún no se envían solos (se muestran para que se vea el plan, sin casillas)
PROXIMOS = [
    ("Facturación y cobranza", "Aviso previo de corte"),
    ("Atención al cliente", "Técnico asignado / en camino"),
    ("Atención al cliente", "Ticket creado / respondido / cerrado"),
    ("Atención al cliente", "Cambio de WiFi ONU"),
    ("Alertas de servicio a clientes", "Caída de servicio en su zona"),
    ("Alertas de servicio a clientes", "Servicio restablecido"),
    ("Alertas de servicio a clientes", "Mantenimiento programado"),
    ("Promociones", "Anuncio / promoción"),
]
CAMPO = {"tipoaviso": "Aviso nueva factura", "tiporecordatorio": "Recordatorios de pago"}


def _op(request) -> int:
    return int(request.state.op["id"]) if getattr(request.state, "op", None) else 0


def _ids_formatos() -> dict:
    return {x["tipoaviso"]: x["id"] for x in filas("SELECT MIN(id) id, tipoaviso FROM formatos GROUP BY tipoaviso")}


def _textos_alerta(t, ids: dict) -> list[dict]:
    from .plantillas import PESTANAS, editor_en_uso
    nom = {k: re.sub(r"<[^>]+>", "", n) for _, _, _, items in PESTANAS for k, n in items if n}
    return [{"canal": c, "nombre": nom.get(k, k), "id": ids.get(k), "url": editor_en_uso(k, ids.get(k)) if ids.get(k) else None}
            for c, k in (("SMS", t[2]), ("Telegram", t[2]), ("Correo", t[3]))] + \
        [{"canal": "WhatsApp", "nombre": "plantilla de Meta (en esta fila)", "wa": True, "url": None}]


def _textos(t, ids: dict, wa: dict) -> list[dict]:
    """Qué tarjeta de Ajustes › Editor plantillas usa cada canal de este aviso (para encontrarla)."""
    from .plantillas import PESTANAS, editor_en_uso
    nom = {k: re.sub(r"<[^>]+>", "", n) for _, _, _, items in PESTANAS for k, n in items if n}
    ed = lambda k: editor_en_uso(k, ids.get(k)) if ids.get(k) or k in ("newfactura", "confirmacion") else None  # noqa: E731
    out = [{"canal": "SMS", "nombre": nom.get(t[4], t[4]), "id": ids.get(t[4]), "url": ed(t[4])}]
    out.append({"canal": "Telegram", "nombre": nom.get(t[5], t[5]), "id": ids.get(t[5]), "url": ed(t[5])})
    if t[6]:
        c = {"factura": "newfactura", "pago": "confirmacion"}.get(t[6], t[6])
        out.append({"canal": "Correo", "nombre": nom.get(c, c), "id": ids.get(c), "url": ed(c)})
    w = wa.get(t[0])
    out.append({"canal": "WhatsApp", "nombre": (w or {}).get("nombre") or "mismo texto del SMS", "id": None, "wa": True})
    return out


@r.get("/mensajeria/configuracion")
def configuracion(request: Request, ok: str = "", error: str = "", cliente: int = 0, tipo: str = ""):
    nt.tablas()
    rg = nt.reglas()
    env = nt.enviados(30)
    filas_ = []
    ids = _ids_formatos()
    wap = nt.wa_plantillas()
    for t in nt.TIPOS:
        filas_.append({"clave": t[0], "nombre": t[1], "grupo": t[2], "campo": CAMPO[nt.campo_de(t[0])], "campo_k": nt.campo_de(t[0]),
                       "correo_ok": bool(t[6]), **rg[t[0]],
                       "textos": _textos(t, ids, wap),
                       "enviados": env.get(t[0], {})})
    w, tg = nt.conf(nt.WA_CLAVES), nt.conf(nt.TG_CLAVES)
    from . import sms
    g = sms._gateway()
    canales = {"sms": bool(g and g.get("state") == "on"), "sms_auto": sms.auto(), "wa": w["wa_activo"] == "on" and bool(w["wa_inbox"]),
               "tg": tg["tgc_activo"] == "on" and bool(tg["tgc_token"])}
    prueba = None
    if cliente and tipo in nt.POR_CLAVE:
        prueba = _simular(cliente, tipo)
    ajustes = {k: nt.ajuste(k) for k in ("notif_auto", "notif_prueba_movil", "notif_prueba_correo")}
    ajustes.update(desde=nt.horario()[0], hasta=nt.horario()[1], hora_rec=nt.ajuste("notif_hora_recordatorios", "09:00"))
    ajustes["rec"] = {i: nt.regla_dias(i) for i in (1, 2, 3)}
    from . import respaldo
    ra, (cel, cor), cf = nt.reglas_alertas(), nt.destinos_alertas(), respaldo.conf()
    alertas = {"filas": [{"clave": t[0], "nombre": t[1], **ra[t[0]], "enviados": env.get(t[0], {}), "textos": _textos_alerta(t, ids)}
                         for t in nt.ALERTAS],
               "celulares": ", ".join(cel), "correos": ", ".join(cor), "correo_activo": envio_correo.activo(),
               "tg": cf["activo"] and cf["alertas"] and bool(cf["token"]) and bool(respaldo.grupos("alertas")),
               "grupos": ", ".join(str(g.get("titulo") or g.get("nombre") or "") for g in respaldo.grupos("alertas"))}
    meta, meta_err = nt.wa_meta()
    from .main import pagina
    return pagina(request, "mensajeria_config.html", titulo="Configuración de mensajes", filas=filas_, proximos=PROXIMOS, al=alertas,
                  meta=meta, meta_err=meta_err, meta_usos=_usos_meta(meta, wap), botones=_botones(),
                  canales=canales, aj=ajustes, ok=ok, error=error, prueba=prueba, tipos=[(t[0], t[1]) for t in nt.TIPOS],
                  cliente=cliente or "", tipo=tipo, wapl=nt.wa_plantillas(), vars_wa=nt.VARS_WA)


# plantillas de Meta que ya existen para avisos que Inventa ISP todavía no manda solo
TPL_PROXIMO = {"tecnico_asignado_inventa": "Técnico asignado / en camino", "ticket_creado_inventa": "Ticket creado",
               "ticket_respondido_inventa": "Ticket respondido", "ticket_cerrado_inventa": "Ticket cerrado",
               "cambio_wifi_inventa": "Cambio de WiFi ONU"}
TPL_MASIVO = ("aviso_mantenimiento_inventa", "averia_zona_inventa", "servicio_restablecido_inventa")


def _usos_meta(meta: list, wap: dict) -> dict:
    """nombre de plantilla -> [(texto, clase)] de dónde se usa: aviso, alerta, Envío masivo o «sin función aún»."""
    nombres = {t[0]: t[1] for t in nt.TIPOS} | {t[0]: "Alerta: " + t[1] for t in nt.ALERTAS}
    out = {}
    for x in meta:
        n = x["nombre"]
        u = [(nombres[k], "uso") for k, w in wap.items() if k in nombres and (w.get("nombre") or "").strip() == n]
        if n in TPL_MASIVO:
            u.append(("Se elige en Envío masivo", "uso"))
        if n in TPL_PROXIMO:
            u.append(("Sin función aún · Próximamente: " + TPL_PROXIMO[n], "prox"))
        out[n] = u or [("Sin usar", "libre")]
    return out


def _botones() -> list:
    """Botón web por aviso, y si el enlace cabe en el SMS (con un cliente de ejemplo)."""
    fx = fila("SELECT f.id, f.idcliente FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.tipo=2 AND u.cedula<>'' "
              "ORDER BY f.id DESC LIMIT 1") or {}
    d = nt._datos(int(fx["idcliente"]), int(fx["id"])) if fx else {}
    out = []
    for t in nt.TIPOS:
        b = nt.boton_web(t[0])
        p = nt._plantilla(t[4]) or {}
        msj = nt._lat1(nt._texto(nt._render(p.get("html") or "", d)))
        n, tope = nt.sms_partes(msj)
        con, cabe = nt.sms_con_enlace(msj, t[0])
        out.append({"clave": t[0], "nombre": t[1], **b, "corto": nt.enlace_corto(b["url"]), "cabe": cabe, "n": n, "tope": tope,
                    "defecto": nt.BOTON_DEFECTO.get(t[0], ("", ""))})
    return out


def _simular(cid: int, tipo: str) -> dict:
    cli = fila("SELECT u.id, u.nombre, u.movil, u.correo, u.estado, a.tipoaviso, a.tiporecordatorio, a.id_telegram "
               "FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE u.id=:i", i=cid)
    if not cli:
        return {"error": f"No existe el cliente {cid}"}
    from .clientes import AVISOS
    t = nt.POR_CLAVE[tipo]
    elegido = dict(AVISOS).get(str(int(cli.get(nt.campo_de(tipo)) or 0)), "Desactivado")
    canales = nt.canales_para(tipo, cli)
    fid = nt._ultima_impaga(cid) if tipo != "pago" else int(nt.valor(
        "SELECT id FROM facturas WHERE idcliente=:c AND estado='pagado' ORDER BY pago DESC, id DESC LIMIT 1", c=cid) or 0)
    if tipo == "factura":
        fid = int(nt.valor("SELECT id FROM facturas WHERE idcliente=:c AND tipo=2 ORDER BY id DESC LIMIT 1", c=cid) or 0)
    d = nt._datos(cid, fid)
    out = []
    for k in canales:
        dest = {"sms": cli["movil"], "wa": cli["movil"], "correo": (cli["correo"] or "").split(",")[0], "telegram": str(int(cli["id_telegram"] or 0) or "")}[k] or ""
        if k == "correo":
            from .diseno import CORREO_DE_MW, CORREOS, correo_html, es_moderno
            ct = CORREO_DE_MW.get(t[6], t[6] if t[6] in CORREOS else "")
            if t[6] in ("factura", "pago") and fid:
                txt = "Asunto: " + correo_html(fid, t[6])[0] + " (con PDF adjunto)"
            elif ct and fid and es_moderno(CORREOS[ct][0]):
                txt = "Asunto: " + correo_html(fid, ct)[0]
            else:
                p = nt._plantilla(t[6]) or {}
                txt = "Asunto: " + nt._render(p.get("asuntofactura") or t[1], d) if p.get("html") else "(sin plantilla de correo)"
        else:
            p = nt._plantilla(t[4] if k != "telegram" else t[5]) or nt._plantilla(t[4]) or {}
            txt = nt._texto(nt._render(p.get("html") or "", d)) or "(sin plantilla)"
            tpl = nt.params_wa(tipo, d) if k == "wa" else None
            if tpl:
                txt = (f"Plantilla de Meta «{tpl['tpl']}» ({tpl['idioma']}) con " +
                       ", ".join(f"{{{{{i}}}}} = {v}" for i, v in tpl["body"].items()) +
                       (f"; botón = {tpl['boton']}" if tpl.get("boton") else ""))
            elif k == "wa":
                txt = "(texto libre, sin plantilla de Meta) " + txt
        out.append({"canal": k, "destino": dest.strip(), "texto": txt})
    return {"cliente": cli, "campo": CAMPO[nt.campo_de(tipo)], "elegido": elegido, "nombre": t[1], "salidas": out}


@r.post("/mensajeria/configuracion")
async def guardar(request: Request):
    f = await request.form()
    nt.tablas()
    with engine.begin() as c:
        for t in nt.TIPOS:
            v = {k: int(f.get(f"{t[0]}__{k}") == "1") for k in ("sms", "wa", "correo", "telegram")}
            if not t[6]:
                v["correo"] = 0
            campo = f.get(f"{t[0]}__campo")
            if campo in nt.CAMPOS_FICHA:
                c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES (:k, :v) ON DUPLICATE KEY UPDATE valor=:v"),
                          {"k": f"notif_campo_{t[0]}", "v": campo})
            c.execute(text("INSERT INTO iw_msg_reglas (tipo, sms, wa, correo, telegram, por, fecha) VALUES (:t, :s, :w, :c, :g, :p, NOW()) "
                           "ON DUPLICATE KEY UPDATE sms=:s, wa=:w, correo=:c, telegram=:g, por=:p, fecha=NOW()"),
                      {"t": t[0], "s": v["sms"], "w": v["wa"], "c": v["correo"], "g": v["telegram"], "p": _op(request)})
    from . import crud
    crud.log(0, _op(request), "Mensajeria: configuración de mensajes guardada")
    return RedirectResponse("/mensajeria/configuracion?ok=" + quote("Configuración guardada"), status_code=303)


@r.post("/mensajeria/configuracion/alertas")
async def alertas_guardar(request: Request):
    """Alertas internas (router / nodo caído): canales, celulares y correos del personal, y plantilla de Meta."""
    f = await request.form()
    nt.tablas()
    volver = lambda **k: RedirectResponse("/mensajeria/configuracion?" + "&".join(f"{a}={quote(b)}" for a, b in k.items()) + "#alertas", status_code=303)  # noqa: E731
    cel, cor = [], nt.partir(f.get("correos"))
    for x in [y for y in re.split(r"[,;\n]+", f.get("celulares") or "") if y.strip()]:
        n = re.sub(r"[\s+()-]", "", x)
        n = n[2:] if len(n) == 11 and n.startswith("51") else n
        if not re.fullmatch(r"9\d{8}", n):
            return volver(error=f"Celular no válido: {x.strip()} (9 dígitos, separados por coma)")
        cel.append(n)
    malo = next((x for x in cor if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", x)), None)
    if malo:
        return volver(error=f"Correo no válido: {malo}")
    from . import crud
    with engine.begin() as c:
        for t in nt.ALERTAS:
            v = {k: int(f.get(f"{t[0]}__{k}") == "1") for k in ("sms", "wa", "correo", "telegram")}
            c.execute(text("INSERT INTO iw_msg_reglas (tipo, sms, wa, correo, telegram, por, fecha) VALUES (:t, :sms, :wa, :correo, :telegram, :p, NOW()) "
                           "ON DUPLICATE KEY UPDATE sms=:sms, wa=:wa, correo=:correo, telegram=:telegram, por=:p, fecha=NOW()"),
                      {"t": t[0], "p": _op(request), **v})
            nombre = "".join(ch for ch in (f.get(f"{t[0]}__nombre") or "").strip().lower() if ch.isalnum() or ch == "_")[:120]
            c.execute(text("INSERT INTO iw_msg_wa_plantillas (tipo, nombre, idioma, categoria, variables, boton, por, fecha) "
                           "VALUES (:t, :n, 'es', 'UTILITY', 'nombre_nodo,fecha', '', :p, NOW()) ON DUPLICATE KEY UPDATE nombre=:n, por=:p, fecha=NOW()"),
                      {"t": t[0], "n": nombre, "p": _op(request)})
    crud.ajustes_guardar({"sms_numero": ",".join(dict.fromkeys(cel)), "correo_notificacion": ",".join(dict.fromkeys(cor))})
    crud.log(0, _op(request), "Alertas internas de router caído: canales y destinos guardados")
    return volver(ok="Alertas internas guardadas")


@r.post("/mensajeria/configuracion/alertas/probar")
def alertas_probar(request: Request):
    from . import crud, respaldo
    res = respaldo.alertar(True, "NODO DE PRUEBA", "0.0.0.0", prueba=True)
    n = [f"{t}: {res[k]}" for k, t in (("telegram", "Telegram (grupos)"), ("sms", "SMS en cola"), ("wa", "WhatsApp en cola"), ("correo", "correos en cola")) if res.get(k)]
    crud.log(0, _op(request), "Alerta de prueba de router caído: " + (", ".join(n) or "sin destino"))
    if not n:
        return RedirectResponse("/mensajeria/configuracion?error=" + quote("La prueba no salió por ningún canal: revisa los canales marcados y los destinos") + "#alertas", status_code=303)
    return RedirectResponse("/mensajeria/configuracion?ok=" + quote("Alerta de prueba: " + ", ".join(n)) + "#alertas", status_code=303)


@r.post("/mensajeria/configuracion/general")
async def general(request: Request):
    f = await request.form()
    import re
    hm = re.compile(r"^\d{2}:\d{2}$")
    desde, hasta, rec = (f.get("desde") or "08:00").strip(), (f.get("hasta") or "21:00").strip(), (f.get("hora_rec") or "09:00").strip()
    if not (hm.match(desde) and hm.match(hasta) and hm.match(rec)) or desde >= hasta:
        return RedirectResponse("/mensajeria/configuracion?error=" + quote("Revisa el horario (HH:MM, desde antes que hasta)"), status_code=303)
    movil = "".join(ch for ch in (f.get("prueba_movil") or "") if ch.isdigit())
    correo = (f.get("prueba_correo") or "").strip()
    if correo and "@" not in correo:
        return RedirectResponse("/mensajeria/configuracion?error=" + quote("El correo de prueba no es válido"), status_code=303)
    for i in (1, 2, 3):
        modo = f.get(f"rec{i}_modo") or "ficha"
        try:
            n = int(f.get(f"rec{i}_dias") or 0)
        except ValueError:
            n = 0
        nt.guardar_ajuste(f"notif_rec{i}", f"{modo}:{max(-60, min(60, n))}" if modo in ("v", "c") else ("off" if modo == "off" else "ficha"))
    auto = "on" if f.get("auto") else ""
    antes = nt.ajuste("notif_auto")
    for k, v in (("notif_hora_desde", desde), ("notif_hora_hasta", hasta), ("notif_hora_recordatorios", rec),
                 ("notif_prueba_movil", movil), ("notif_prueba_correo", correo), ("notif_auto", auto)):
        nt.guardar_ajuste(k, v)
    if auto and not antes:  # al encender: los recordatorios de hoy no se mandan de golpe si ya pasó la hora (empiezan mañana)
        from datetime import datetime
        if datetime.now().strftime("%H:%M") >= rec:
            nt.guardar_ajuste("notif_recordatorios_dia", datetime.now().date().isoformat())
    from . import crud
    crud.log(0, _op(request), f"Mensajeria: avisos automáticos a clientes {'ENCENDIDOS' if auto else 'apagados'}"
             + (f" (modo prueba: {movil or '-'} / {correo or '-'})" if movil or correo else ""))
    return RedirectResponse("/mensajeria/configuracion?ok=" + quote("Avisos automáticos " + ("encendidos" if auto else "apagados")), status_code=303)


@r.post("/mensajeria/configuracion/botones")
async def botones_guardar(request: Request):
    """Botón web al final de cada aviso: texto (25 caracteres, como Meta), enlace y si el enlace va escrito en el SMS."""
    f = await request.form()
    nt.tablas()
    for t in nt.TIPOS:
        k = t[0]
        url = (f.get(f"{k}__url") or "").strip()
        if url and not re.fullmatch(r"https://[^\s<>\"']+", url):
            return RedirectResponse("/mensajeria/configuracion?error=" + quote(f"Enlace no válido en {t[1]}: debe empezar con https://") + "#botones", status_code=303)
        texto = " ".join((f.get(f"{k}__texto") or "").split())[:25]
        nt.guardar_ajuste("btn_web:" + k, json.dumps({"texto": texto, "url": url, "sms": f.get(f"{k}__sms") == "1"}, ensure_ascii=False))
    from . import crud
    crud.log(0, _op(request), "Mensajeria: botones web de los avisos guardados")
    return RedirectResponse("/mensajeria/configuracion?ok=" + quote("Botones guardados") + "#botones", status_code=303)


@r.post("/mensajeria/configuracion/wa-meta")
def wa_meta_actualizar():
    """Vuelve a leer de Chatwoot las plantillas de Meta (solo lectura)."""
    lista, err = nt.wa_meta(refrescar=True)
    q = ("error=" + quote("No se pudo leer Chatwoot: " + err)) if err else ("ok=" + quote(f"{len(lista)} plantillas leídas de Chatwoot"))
    return RedirectResponse("/mensajeria/configuracion?" + q + "#wa-meta", status_code=303)


@r.post("/mensajeria/configuracion/whatsapp")
async def whatsapp(request: Request):
    """Plantilla de Meta (WhatsApp oficial) por aviso: nombre, idioma, categoría, variables {{1}}, {{2}}… y botón."""
    f = await request.form()
    nt.tablas()
    validas = dict(nt.VARS_WA)
    with engine.begin() as c:
        for t in nt.TIPOS:
            k = t[0]
            nombre = "".join(ch for ch in (f.get(f"{k}__nombre") or "").strip().lower() if ch.isalnum() or ch == "_")[:120]
            idioma = "".join(ch for ch in (f.get(f"{k}__idioma") or "es").strip() if ch.isalnum() or ch == "_")[:10] or "es"
            cat = (f.get(f"{k}__categoria") or "UTILITY").strip().upper()
            cat = cat if cat in ("UTILITY", "MARKETING") else "UTILITY"
            var = ",".join(v for v in [x.strip() for x in (f.get(f"{k}__variables") or "").replace(" ", ",").split(",")] if v in validas)
            boton = "".join((f.get(f"{k}__boton") or "").split())[:200]
            c.execute(text("INSERT INTO iw_msg_wa_plantillas (tipo, nombre, idioma, categoria, variables, boton, por, fecha) "
                           "VALUES (:t, :n, :i, :c, :v, :b, :p, NOW()) ON DUPLICATE KEY UPDATE nombre=:n, idioma=:i, categoria=:c, "
                           "variables=:v, boton=:b, por=:p, fecha=NOW()"),
                      {"t": k, "n": nombre, "i": idioma, "c": cat, "v": var, "b": boton, "p": _op(request)})
    from . import crud
    crud.log(0, _op(request), "Mensajeria: plantillas de WhatsApp (Meta) guardadas")
    return RedirectResponse("/mensajeria/configuracion?ok=" + quote("Plantillas de WhatsApp guardadas") + "#wa-plantillas", status_code=303)


# ---------------------------------------------------------------- vista previa (ojo de cada fila)
_FICHA_CANAL = {"sms": "SMS, Correo + SMS o Telegram + SMS", "wa": "SMS, Correo + SMS o Telegram + SMS",
                "correo": "Correo, Correo + SMS o Correo + Telegram", "telegram": "Telegram, Correo + Telegram o Telegram + SMS"}


def _wa_texto(pl: dict, d: dict, tipo: str = "") -> dict:
    """Mensaje de WhatsApp como lo verá el cliente: cuerpo de la plantilla de Meta (copia de Chatwoot) con sus variables llenas."""
    from .wa_cuerpos import CUERPOS, PIE
    tpl = nt.params_wa("", d, pl) if (pl.get("nombre") or "").strip() else None
    if not tpl:
        return {}
    vals = {str(i): str(v) for i, v in tpl["body"].items()}
    llenar = lambda txt: re.sub(r"\{\{(\d+)\}\}", lambda m: vals.get(m.group(1), m.group(0)), txt or "")  # noqa: E731
    mt = nt.wa_meta_dict().get(tpl["tpl"])
    bw = nt.boton_web(tipo) if tipo in nt.BOTON_DEFECTO else {}
    if mt:
        bts = [{"texto": b["texto"], "url": b["url"].replace("{{1}}", tpl.get("boton") or "") if b["tipo"] == "URL" else (b["tel"] or "")}
               for b in mt["botones"]]
        out = {"encabezado": mt["encabezado"], "texto": llenar(mt["cuerpo"]), "pie": mt["pie"], "tpl": tpl["tpl"], "botones": bts,
               "estado": mt["estado_txt"]}
        if mt["estado"] != "APPROVED":
            out["nota"] = f"La plantilla está «{mt['estado_txt']}» en Meta: mientras no esté aprobada, este WhatsApp no sale."
        if bw.get("url") and not any(b["url"].rstrip("/") == bw["url"].rstrip("/") for b in bts):
            out["boton_falta"] = f"Botón «{bw['texto']}» → {bw['url']}: aún no está en la plantilla de Meta (se agrega allá y Meta la revisa)."
        if mt["nvars"] != len(vals):
            out["nota"] = (out.get("nota", "") + f" La plantilla tiene {mt['nvars']} variables y aquí hay {len(vals)}: revisa el orden.").strip()
        return out
    c = CUERPOS.get(tpl["tpl"])
    if c:
        cuerpo = llenar(c["cuerpo"])
        out = {"encabezado": c["encabezado"], "texto": cuerpo, "pie": PIE, "tpl": tpl["tpl"], "boton": tpl.get("boton") or ""}
        if bw.get("url"):
            out["boton_falta"] = f"Botón «{bw['texto']}» → {bw['url']}: no se pudo confirmar en Chatwoot si la plantilla ya lo tiene."
        return out
    return {"tpl": tpl["tpl"], "boton": tpl.get("boton") or "",
            "texto": "Plantilla «" + tpl["tpl"] + "» con: " + ", ".join(f"{{{{{i}}}}} = {v}" for i, v in vals.items()),
            "nota": "Esta plantilla no es de las INVENTA: aquí se ven solo los datos que se le pasan."}


@r.get("/mensajeria/configuracion/vista.json")
def vista(request: Request, tipo: str, sms: int = 0, wa: int = 0, correo: int = 0, telegram: int = 0, campo: str = "",
          wa_nombre: str | None = None, wa_variables: str | None = None, wa_boton: str | None = None, wa_idioma: str = "es",
          celulares: str | None = None, correos: str | None = None):
    from fastapi.responses import JSONResponse
    marcado = {"sms": sms, "wa": wa, "correo": correo, "telegram": telegram}
    al = {t[0]: t for t in nt.ALERTAS}
    out, info = [], {}
    ids = _ids_formatos()
    if tipo in al:
        t = al[tipo]
        caido = tipo == "router_caido"
        d = {"nombre_nodo": "Nodo Tucume", "ip_nodo": "10.10.0.1", "fecha": nt.datetime.now().strftime("%d/%m/%Y %H:%M")}
        cel, cor = nt.destinos_alertas()
        if celulares is not None:
            cel = [x for x in nt.partir(celulares) if x.lstrip("+").isdigit()]
        if correos is not None:
            cor = [x for x in nt.partir(correos) if "@" in x]
        txt = nt._texto(nt._render((nt._plantilla(t[2]) or {}).get("html") or "", d)) or \
            f"Router {'desconectado' if caido else 'conectado'}: {d['nombre_nodo']} ({d['ip_nodo']}) {d['fecha']}"
        pl = {**(nt.wa_plantillas().get(tipo) or {})}
        if wa_nombre is not None:
            pl["nombre"] = wa_nombre
        pl.update(variables="nombre_nodo,fecha", boton="", idioma=wa_idioma or "es", categoria=pl.get("categoria") or "UTILITY")
        for k in ("sms", "wa", "correo", "telegram"):
            x = {"canal": k, "activo": bool(marcado[k])}
            if k in ("sms", "wa"):
                x["destino"] = ", ".join(cel) or "(sin celulares del personal)"
            if k == "sms":
                x["texto"] = txt
            elif k == "wa":
                x.update(_wa_texto(pl, d, tipo) or {"texto": txt, "nota": "Sin plantilla de Meta: va como texto libre y solo llega si ese celular escribió en las últimas 24 h."})
            elif k == "telegram":
                x.update(destino="Grupos de alertas de Telegram", texto=txt)
            else:
                from .diseno import correo_alerta_html
                mod = correo_alerta_html(caido, {"nombre": d["nombre_nodo"], "ip": d["ip_nodo"], "fecha": d["fecha"]})
                if mod:
                    x.update(destino=", ".join(cor) or "(sin correos del personal)", asunto=mod[0], html=mod[1])
                    out.append(x)
                    continue
                p = nt._plantilla(t[3]) or {}
                from .diseno import ajustes as _aj
                x.update(destino=", ".join(cor) or "(sin correos del personal)",
                         asunto=("Nodo caído: " if caido else "Nodo en línea: ") + d["nombre_nodo"],
                         html=nt._render(p.get("html") or "", {**d, "url_logo": _aj()["url_logo_correo"]}) or f"<p>{txt}</p>")
            out.append(x)
        urls = {x["canal"]: x.get("url") for x in _textos_alerta(t, ids)}
        for x in out:
            x["editar"] = urls.get({"sms": "SMS", "telegram": "Telegram", "correo": "Correo"}.get(x["canal"], ""))
        return JSONResponse({"nombre": t[1], "ejemplo": "Ejemplo con un nodo de prueba.", "salidas": out, "info": info})
    t = nt.POR_CLAVE.get(tipo)
    if not t:
        return JSONResponse({"error": "Aviso desconocido"}, status_code=404)
    campo = campo if campo in nt.CAMPOS_FICHA else nt.campo_de(tipo)
    q = ("SELECT f.id, f.idcliente FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.estado='pagado' AND u.cedula<>'' "
         "ORDER BY f.id DESC LIMIT 1") if tipo == "pago" else \
        ("SELECT f.id, f.idcliente FROM facturas f JOIN usuarios u ON u.id=f.idcliente WHERE f.tipo=2 AND u.cedula<>'' "
         + ("" if tipo in ("factura", "bienvenida") else "AND f.estado='No pagado' ") + "ORDER BY f.id DESC LIMIT 1")
    fx = fila(q) or {}
    fid, cid = int(fx.get("id") or 0), int(fx.get("idcliente") or 0)
    d = nt._datos(cid, fid) if cid else {}
    pl = {**(nt.wa_plantillas().get(tipo) or {})}
    for k, v in (("nombre", wa_nombre), ("variables", wa_variables), ("boton", wa_boton)):
        if v is not None:
            pl[k] = v
    pl.setdefault("categoria", "UTILITY")
    pl["idioma"] = wa_idioma or pl.get("idioma") or "es"
    for k in ("sms", "wa", "correo", "telegram"):
        x = {"canal": k, "ficha": _FICHA_CANAL[k], "activo": bool(marcado[k])}
        if k == "correo" and not t[6]:
            x.update(activo=False, sin_plantilla=True, texto="Este aviso no tiene plantilla de correo.")
            out.append(x)
            continue
        if k == "correo":
            from .diseno import CORREO_DE_MW, CORREOS, correo_html, es_moderno
            ct = CORREO_DE_MW.get(t[6], t[6] if t[6] in CORREOS else "")
            if t[6] in ("factura", "pago") and fid:
                x["asunto"], x["html"] = correo_html(fid, t[6])
                x["adjunto"] = "Recibo en PDF adjunto"
            elif ct and fid and es_moderno(CORREOS[ct][0]):
                x["asunto"], x["html"] = correo_html(fid, ct)
            else:
                p = nt._plantilla(t[6]) or {}
                from .diseno import ajustes as _aj
                x["asunto"] = nt._render(p.get("asuntofactura") or t[1], d)
                x["html"] = nt._render(p.get("html") or "", {**d, "url_logo": _aj()["url_logo_correo"]}) or "<p>(sin plantilla de correo)</p>"
        else:
            p = nt._plantilla(t[4] if k != "telegram" else t[5]) or nt._plantilla(t[4]) or {}
            txt = nt._texto(nt._render(p.get("html") or "", d)) or "(sin plantilla)"
            if k == "wa":
                x.update(_wa_texto(pl, d, tipo) or {"texto": txt, "nota": "Sin plantilla de Meta: va como texto libre (igual que el SMS) y solo llega si el cliente escribió en las últimas 24 h."})
            elif k == "sms":
                x["texto"], puesto = nt.sms_con_enlace(nt._lat1(txt), tipo)
                b = nt.boton_web(tipo)
                if b["url"] and b["sms"] and not puesto:
                    n, tope = nt.sms_partes(nt._lat1(txt))
                    x["nota"] = f"El enlace {nt.enlace_corto(b['url'])} no se agrega: este SMS ya usa {n} de {tope} caracteres y lo partiría en dos."
            else:
                x["texto"] = txt
        out.append(x)
    urls = {x["canal"]: x.get("url") for x in _textos(t, ids, {})}
    for x in out:
        x["editar"] = urls.get({"sms": "SMS", "telegram": "Telegram", "correo": "Correo"}.get(x["canal"], ""))
    info = {"campo": CAMPO[campo], "cliente": d.get("nombre_cliente") or ""}
    return JSONResponse({"nombre": t[1], "ejemplo": f"Ejemplo con datos de {d.get('nombre_cliente') or 'un cliente'}.",
                         "salidas": out, "info": info})
