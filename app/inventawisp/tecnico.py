"""ERP › Técnico: la agenda del técnico y el cierre de la instalación en campo (pensado para el celular).

Flujo:
  1. El operador de MikroWISP, en Clientes › Instalaciones, le asigna el pre registro (Asignar técnico, fecha y hora)
     y acepta la instalación (crea el cliente con su PPPoE, plan y router). Eso llega solo al ERP (ventas_campo.sincronizar).
  2. El técnico ve en ERP › Técnico su agenda: atrasadas, hoy y próximas, con dirección, referencia, celular, mapa,
     horario que pidió el cliente, observaciones del operador, plan y usuario PPPoE.
  3. «Iniciar instalación»: la venta pasa a En curso (lo ven vendedor, supervisor y oficina).
  4. En el sitio anota lo del servicio que el operador ya creó: ubicación GPS (se espera precisión de 10 m o menos),
     caja NAP y puerto, serie de la ONU / router del cliente y su WiFi. Se guarda en ese servicio (tblservicios).
     Velocidad, usuario PPPoE y accesos no los toca: los pone el operador. En un servicio adicional del mismo cliente
     es lo mismo: solo equipo y ubicación.
  5. «Confirmar instalada»: solo el técnico (u oficina por él) cierra la venta; necesita recursos y ubicación.
     Si no se puede: «Reprogramar» con fecha y motivo; la oficina decide si se anula.
Permiso: crm/campo/tecnico (tipo de operador Técnico ERP). Quien tiene crm/campo/asignar ve la agenda de cualquier técnico.
"""
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Request
from sqlalchemy import text

from . import fotos
from . import crud, ventas_campo as vc
from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/erp/tecnico"
PRECISION_OK = 10          # metros


def _puede(request, permiso):
    return vc._puede(request, permiso)


def _cuadrillas_de(lid: int) -> list[int]:
    """Cuadrillas a las que pertenece (o lidera) la ficha de Personal vinculada a este usuario."""
    p = fila("SELECT id, grupo_id FROM iw_crm_personal WHERE operador_id=:o AND interno=0", o=lid)
    if not p:
        return []
    ids = {int(x["id"]) for x in filas("SELECT id FROM iw_rrhh_grupos WHERE tipo='cuadrilla' AND lider_id=:p", p=p["id"])}
    if p["grupo_id"]:
        ids.add(int(p["grupo_id"]))
    return sorted(ids)


def _filtro(lid: int) -> str:
    cu = _cuadrillas_de(lid)
    return f"(v.tecnico_id={int(lid)}" + (f" OR v.cuadrilla_id IN ({','.join(map(str, cu))})" if cu else "") + ")"


def _es_mia(request, v) -> bool:
    if _puede(request, "asignar"):
        return True
    lid = vc._op(request)
    return int(v["tecnico_id"] or 0) == lid or (v.get("cuadrilla_id") and int(v["cuadrilla_id"]) in _cuadrillas_de(lid))


def _servicios(cid: int):
    return filas("SELECT s.id, s.descripcion, s.pppuser, s.coordenadas, s.idnap, s.portnap, s.onu_sn, s.onu_ssid_wifi, s.onu_password_wifi, "
                 "s.instalado, s.direccion, s.nodo, sv.nodo nrouter, p.plan FROM tblservicios s LEFT JOIN server sv ON sv.id=s.nodo "
                 "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.idcliente=:c ORDER BY s.id", c=cid) if cid else []


SIN_SERVICIO = "Falta que la oficina asigne los recursos de esta venta (el servicio adicional, o cuál servicio se migra) en la ficha del cliente"


def _servicio_de(v, servicios):
    """El servicio de esta venta: el que se anotó al trabajarla, si no el más nuevo del cliente.
    En un servicio adicional sin servicio creado no hay ninguno: nunca el que el cliente ya tenía (venta 3365, 22/12)."""
    sid = int(v.get("servicio_id") or 0)
    for s in servicios:
        if int(s["id"]) == sid:
            return s
    if v.get("tipo") == "adicional" or (v.get("tipo") == "migracion" and len(servicios) > 1):  # migración: el que eligió la oficina
        return None
    return servicios[-1] if servicios else None


def _elegido(v, servicios, sid: int):
    """El servicio que el técnico marcó en su pantalla; en adicional y migración, siempre el de la venta (nunca otro del cliente)."""
    if v.get("tipo") in vc.PARA_CLIENTES:
        return _servicio_de(v, servicios)
    return next((x for x in servicios if int(x["id"]) == sid), None) or _servicio_de(v, servicios)


@una_vez
def tablas():
    vc.tablas()
    with engine.begin() as c:
        for col in ("servicio_id INT NOT NULL DEFAULT 0", "iniciado DATETIME NULL", "gps_precision INT NULL"):
            c.execute(text(f"ALTER TABLE iw_erp_ventas ADD COLUMN IF NOT EXISTS {col}"))
    # usuarios «Técnico ERP» creados antes de esta pantalla: se les suma su permiso (sin quitarles nada)
    from . import acceso, accesos
    accesos.tablas()
    for x in filas("SELECT a.login_id, COALESCE(NULLIF(a.perfil, ''), p.rol) rol, l.acceso FROM iw_erp_acceso a JOIN login l ON l.id=a.login_id "
                   "LEFT JOIN iw_crm_personal p ON p.operador_id=a.login_id WHERE a.solo_erp=1"):
        if x["rol"] in ("tecnico", "lider_cuadrilla") and "tecnico" not in (x["acceso"] or ""):
            accesos.sumar_permisos(int(x["login_id"]), x["rol"])
            acceso.olvidar(int(x["login_id"]))


_LISTO = False


def _listo():
    global _LISTO
    if not _LISTO:
        tablas()
        _LISTO = True


# ---------------------------------------------------------------- agenda
@r.get(BASE)
def agenda(request: Request, tec: int = 0):
    """Agenda del técnico: sirve a los 3 tipos (instalador, planta externa, planta interna). Instalaciones de ventas
    y órdenes de trabajo (averías, mantenimientos, trabajos de planta), cada una con «Cómo llegar» y la ruta del día."""
    _listo()
    vc.sincronizar()
    from . import ordenes, planta
    lid = vc._op(request)
    jefe_pl = _puede(request, "planta")
    ver_otros = _puede(request, "asignar") or _puede(request, "ordenes") or jefe_pl
    if tec and ver_otros:
        lid = tec
    rows = filas(vc.SELECT + f"WHERE {_filtro(lid)} AND v.estado IN ('asignada','en_curso','reprogramada') "
                 "ORDER BY v.estado='en_curso' DESC, v.fecha_prog IS NULL, v.fecha_prog, v.id")
    hoy = date.today()
    grupos = {"curso": [], "atrasadas": [], "hoy": [], "proximas": [], "sin_fecha": []}
    for x in rows:
        vc._decorar(x)
        fp = x["fecha_prog"]
        x["adicional"] = bool(x["cliente_id"]) and (valor("SELECT COUNT(*) FROM tblservicios WHERE idcliente=:c", c=x["cliente_id"]) or 0) > 1
        x["dest"] = ordenes._gps_ok(x.get("coordenadas")) or ordenes._gps_cliente(int(x["cliente_id"] or 0))
        k = ("curso" if x["estado"] == "en_curso" else "sin_fecha" if not fp else "atrasadas" if fp.date() < hoy
             else "hoy" if fp.date() == hoy else "proximas")
        grupos[k].append(x)
    hechas = filas(vc.SELECT + f"WHERE {_filtro(lid)} AND v.estado='instalada' AND v.instalado>=:d ORDER BY v.instalado DESC",
                   d=datetime.combine(hoy - timedelta(days=7), datetime.min.time()))
    for x in hechas:
        vc._decorar(x)
    tecnicos = []
    if ver_otros:
        vistos = {}
        for t in filas("SELECT DISTINCT l.id, l.nombre FROM iw_erp_ventas v JOIN login l ON l.id=v.tecnico_id "
                       "WHERE v.estado IN ('asignada','en_curso','reprogramada')"):
            vistos[int(t["id"])] = t["nombre"]
        me = vc.yo(request)
        from . import rrhh
        cond = " AND " + rrhh.A_CARGO_SQL if jefe_pl and me and me["rol"] == "jefe_planta" and not _puede(request, "asignar") else ""
        for t in filas("SELECT DISTINCT p.operador_id id, COALESCE(l.nombre, p.nombre) nombre FROM iw_crm_personal p JOIN login l ON l.id=p.operador_id "
                       f"WHERE p.activo=1 AND p.interno=0 AND p.rol IN ('tecnico','lider_cuadrilla'){cond}", **({"j": me["id"]} if cond else {})):
            vistos.setdefault(int(t["id"]), t["nombre"])
        tecnicos = [{"id": k, "nombre": n} for k, n in sorted(vistos.items(), key=lambda z: (z[1] or "").lower())]
    nombre = valor("SELECT nombre FROM login WHERE id=:i", i=lid) or ""
    pid = valor("SELECT id FROM iw_crm_personal WHERE operador_id=:o AND interno=0 LIMIT 1", o=lid) or 0
    mi_meta = planta.mi_meta_tecnico(int(pid), lid) if pid else None
    funciones = []
    if pid:
        planta.tablas()
        funciones = [planta.FUNCIONES.get(f["funcion"], f["funcion"]).replace("Técnico de ", "").replace("Técnico ", "").capitalize()
                     for f in filas("SELECT funcion FROM iw_erp_tecnico_funciones WHERE personal_id=:p ORDER BY funcion", p=pid)]
    ords = ordenes.del_tecnico(lid)
    fts = fotos.de("orden", [o["id"] for o in ords])
    for o in ords:
        o["dest"] = o.get("coordenadas") or ""
        o["gps_cli"] = ordenes._gps_cliente(int(o.get("cliente_id") or 0), int(o.get("servicio_id") or 0)) if o.get("cliente_id") else ""
        o["fotos"] = fts.get(int(o["id"]), [])
    for o in ords:
        o["wifi"] = ordenes.wifi_de(o) if o.get("cliente_id") else {}
    from . import kardex as _kx
    for o in ords:
        o["n_mat"] = len(_kx.materiales_de("orden", int(o["id"])))
        if o["tipo"] == "recojo":
            from . import recojo as _rc
            o["rec"] = _rc.resumen(int(o["id"])) if _rc.pendientes_de_marcar(int(o["id"])) >= 0 else {}
    ords_hoy = ordenes.cerradas_hoy(lid)
    fh = fotos.de("orden", [o["id"] for o in ords_hoy])
    for o in ords_hoy:
        o["fotos"] = fh.get(int(o["id"]), [])
    # Julio 18/12: desde la bandeja, clic en el técnico abre su vista con esa orden (aunque ya esté cerrada)
    consulta = None
    q_o = int(request.query_params.get("o") or 0) if str(request.query_params.get("o") or "").isdigit() else 0
    if q_o and ver_otros:
        if any(int(x["id"]) == q_o for x in ords):
            consulta = {"id": q_o, "abierta": True}
        else:
            x = fila(ordenes.SELECT + "WHERE o.id=:i", i=q_o)
            if x:
                consulta = ordenes._decorar(x)
                consulta["fotos"] = fotos.de("orden", [q_o]).get(q_o, [])
                consulta["mats"] = _kx.materiales_de("orden", q_o)
                ords_hoy = [x for x in ords_hoy if int(x["id"]) != q_o]  # no se muestra dos veces
    ords_planta = [o for o in ords if o["de_planta"]]
    ords_otras = [o for o in ords if not o["de_planta"]]
    # ruta del día: lo que está en curso, atrasado o es de hoy y tiene coordenadas (Google Maps admite 9 paradas intermedias)
    paradas = [x["dest"] for k in ("curso", "atrasadas", "hoy") for x in grupos[k] if x["dest"]]
    paradas += [o["dest"] for o in ords if o["dest"] and (o["estado"] == "en_curso" or not o["fecha_prog"] or o["fecha_prog"].date() <= hoy)]
    paradas = list(dict.fromkeys(paradas))[:10]
    ruta = ""
    if paradas:
        ruta = "https://www.google.com/maps/dir/?api=1&travelmode=driving&destination=" + paradas[-1]
        if len(paradas) > 1:
            ruta += "&waypoints=" + "%7C".join(paradas[:-1])
    from . import kardex
    alm_pend = kardex.pendientes_login(lid)
    return vc._pagina(request, "erp_tecnico.html", titulo="Técnico", alm_pend=alm_pend, grupos=grupos, hechas=hechas, tecnicos=tecnicos, mi_meta=mi_meta,
                      ords=ords, ords_planta=ords_planta, ords_otras=ords_otras, funciones=funciones, ruta=ruta, nparadas=len(paradas),
                      tec=lid if ver_otros else 0, ntec=nombre, total=len(rows), f_cats=fotos.CATEGORIAS, motivos=ordenes.MOTIVOS_CAMBIO, motivos_ubic=ordenes.MOTIVOS_UBIC, ords_hoy=ords_hoy, hoy_d=hoy, consulta=consulta)


# ---------------------------------------------------------------- trabajo
@r.get(BASE + "/{vid:int}")
def trabajo(request: Request, vid: int):
    from . import ordenes
    _listo()
    vc.sincronizar()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return vc._ir(BASE, error="Ese trabajo no está asignado a ti")
    servicios = _servicios(int(v["cliente_id"] or 0))
    s = _servicio_de(v, servicios)
    naps = filas("SELECT id, descripcion, puertos FROM nap ORDER BY descripcion")
    ocupados = {}
    if s and s["idnap"]:
        for x in filas("SELECT portnap, idcliente FROM tblservicios WHERE idnap=:n AND id<>:s", n=s["idnap"], s=s["id"]):
            ocupados[int(x["portnap"] or 0)] = int(x["idcliente"])
    inst = fila("SELECT id, estate, notas FROM instalaciones WHERE id=:i", i=v["instalacion_id"]) if v["instalacion_id"] else None
    obs = vc.obs_operador(inst["notas"]) if inst else ""
    adicional = len(servicios) > 1
    log = filas("SELECT g.*, l.nombre nop FROM iw_erp_ventas_log g LEFT JOIN login l ON l.id=g.operador WHERE g.venta_id=:i ORDER BY g.id DESC LIMIT 15", i=vid)
    falta = []
    if not v["cliente_id"]:
        falta.append("que el operador asigne los recursos (Aceptar instalación)")
    elif not s and v["tipo"] == "adicional":
        falta.append("que la oficina cree el servicio adicional en la ficha del cliente")
    elif not s and v["tipo"] == "migracion":
        falta.append("que la oficina elija qué servicio se migra")
    if not s or "," not in (s["coordenadas"] or ""):
        falta.append("la ubicación GPS del servicio")
    return vc._pagina(request, "erp_tecnico_ver.html", titulo=f"Trabajo Nº {vid}", v=v, vid=vid, s=s, servicios=servicios, naps=naps,
                      ocupados=ocupados, obs=obs, adicional=adicional, log=log, falta=falta, hoy=date.today().isoformat(),
                      franjas=vc.FRANJAS, precision_ok=PRECISION_OK, oficina=_puede(request, "asignar"),
                      fs=fotos.de("venta", [vid]).get(vid, []), f_cats=fotos.CATEGORIAS, editable=_editable(v), mismo_dia=_mismo_dia(v), sols=solicitudes_de(vid),
                      motivos_cambio=ordenes.MOTIVOS_CAMBIO, mats=_mats("venta", vid))


def _mats(tipo: str, tid: int) -> list[dict]:
    from . import kardex
    return kardex.materiales_de(tipo, tid)


def _editable(v) -> bool:
    """Datos del servicio editables por el técnico mientras el trabajo está abierto; ya completado, solo el WiFi
    hasta el fin del mismo día (Julio 07/12: a veces se cambia); NAP, ONU y GPS quedan cerrados. Después solo la oficina."""
    if v["estado"] in ("en_curso", "asignada", "reprogramada"):
        return True
    ins = v.get("instalado")
    return v["estado"] == "instalada" and bool(ins) and ins.date() == date.today()


def _ubicacion_olt(request, v, s, coord: str) -> str:
    """Lleva la ubicación nueva a la ONU vinculada en InventaOLT (Julio 07/12). Nunca bloquea el guardado."""
    from . import olt
    e = olt.ubicacion_servicio(int(s["id"]), coord)
    if e:
        crud.log(int(v["cliente_id"]), vc._op(request), f"Ubicación a InventaOLT (servicio {s['id']}): {e[:150]}")
    return e


@r.post(BASE + "/{vid:int}/iniciar")
def iniciar(request: Request, vid: int):
    _listo()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return vc._ir(BASE, error="Ese trabajo no está asignado a ti")
    from .ordenes import trabajo_en_curso
    abierta = trabajo_en_curso(lid=int(v.get("tecnico_id") or 0) or vc._op(request), salvo_venta=vid)
    if abierta:
        return vc._ir(f"{BASE}/{vid}", error=f"Primero termina {abierta}: no puedes iniciar otra actividad mientras tengas una en curso")
    try:
        vc._paso(vid, ("asignada", "reprogramada"), vc._op(request), "en_curso", "Instalación iniciada por el técnico",
                 {"iniciado": datetime.now()})
    except ValueError as e:
        return vc._ir(f"{BASE}/{vid}", error=str(e))
    return vc._ir(f"{BASE}/{vid}", ok="Instalación iniciada")


def _coord(s: str) -> str:
    try:
        la, lo = [float(x) for x in (s or "").replace(" ", "").split(",")[:2]]
    except ValueError:
        raise ValueError("Toma la ubicación con el GPS (latitud,longitud)") from None
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        raise ValueError("Coordenadas fuera de rango")
    return f"{la:.7f},{lo:.7f}"


@r.post(BASE + "/{vid:int}/datos")
async def datos(request: Request, vid: int):
    """Guarda en el servicio del cliente lo que anota el técnico: ubicación, caja NAP y puerto, ONU / router y WiFi."""
    _listo()
    form = await request.form()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return vc._ir(BASE, error="Ese trabajo no está asignado a ti")
    try:
        if not _editable(v):
            raise ValueError("Este trabajo ya se cerró: el WiFi solo se corrige el mismo día en que se completó; después, la oficina")
        servicios = _servicios(int(v["cliente_id"] or 0))
        if not servicios:
            raise ValueError("Aún no hay servicio: el operador primero asigna los recursos (Aceptar instalación)")
        sid = int(form.get("servicio_id") or 0)
        s = _elegido(v, servicios, sid)
        if not s:
            raise ValueError(SIN_SERVICIO)
        if v["estado"] == "instalada":  # ya completada (mismo día): solo se corrige el WiFi; NAP, ONU y GPS quedan cerrados
            w = {k: (form.get(k) or "").strip()[:100] for k in ("onu_ssid_wifi", "onu_password_wifi")}
            w = {k: x for k, x in w.items() if x and x != str(s.get(k) or "")}
            if w:
                with engine.begin() as c:
                    c.execute(text("UPDATE tblservicios SET " + ", ".join(f"{k}=:{k}" for k in w) + " WHERE id=:__s AND idcliente=:__c"),
                              {**w, "__s": s["id"], "__c": v["cliente_id"]})
                    vc._log(c, vid, vc._op(request), "", f"Servicio Nº {s['id']}: corrigió " +
                            ", ".join({"onu_ssid_wifi": "WiFi", "onu_password_wifi": "clave WiFi"}[k] for k in w) + " después de completar")
            return vc._ir(f"{BASE}/{vid}", ok="WiFi guardado." if w else "Sin cambios en el WiFi.")
        coord = _coord(form.get("ubicacion"))
        prec = int(float(form.get("gps_precision") or 0)) or None
        nap = int(form.get("idnap") or 0)
        puerto = int(form.get("portnap") or 0)
        if nap:
            tope = valor("SELECT puertos FROM nap WHERE id=:i", i=nap)
            if tope is None:
                raise ValueError("Caja NAP no existe")
            if not puerto or puerto > int(tope or 0):
                raise ValueError(f"Elige el puerto de la caja (1 a {int(tope or 0)})")
            otro = valor("SELECT idcliente FROM tblservicios WHERE idnap=:n AND portnap=:p AND id<>:s LIMIT 1", n=nap, p=puerto, s=s["id"])
            if otro:
                raise ValueError(f"El puerto {puerto} de esa caja ya lo usa el cliente Nº {otro}")
        onu = "".join((form.get("onu_sn") or "").split()).upper()[:100]
        ssid = (form.get("onu_ssid_wifi") or "").strip()[:100]
        clave = (form.get("onu_password_wifi") or "").strip()[:100]
        sets = {"coordenadas": coord, "idnap": nap, "portnap": puerto if nap else 0}
        if onu:
            sets["onu_sn"] = onu
        if ssid:
            sets["onu_ssid_wifi"] = ssid
        if clave:
            sets["onu_password_wifi"] = clave
        cambios = [k for k in sets if str(s.get(k) or "") != str(sets[k])]
        with engine.begin() as c:
            c.execute(text("UPDATE tblservicios SET " + ", ".join(f"{k}=:{k}" for k in sets) + " WHERE id=:__s AND idcliente=:__c"),
                      {**sets, "__s": s["id"], "__c": v["cliente_id"]})
            c.execute(text("UPDATE iw_erp_ventas SET servicio_id=:s, coordenadas=:co, gps_precision=:p, actualizado=NOW() WHERE id=:i"),
                      {"s": s["id"], "co": coord, "p": prec, "i": vid})
            nom = {"coordenadas": "ubicación", "idnap": "caja NAP", "portnap": "puerto", "onu_sn": "ONU / router", "onu_ssid_wifi": "WiFi",
                   "onu_password_wifi": "clave WiFi"}
            if cambios:
                vc._log(c, vid, vc._op(request), "", f"Servicio Nº {s['id']}: anotó " + ", ".join(nom[k] for k in cambios)
                        + (f" (GPS ±{prec} m)" if prec and "coordenadas" in cambios else ""))
    except ValueError as e:
        return vc._ir(f"{BASE}/{vid}", error=str(e))
    aviso = f" Ojo: el GPS marcó ±{prec} m; si puedes, vuelve a tomarlo." if prec and prec > PRECISION_OK else ""
    if "coordenadas" in cambios:
        e_ub = _ubicacion_olt(request, v, s, coord)
        aviso += f" InventaOLT: no se actualizó la ubicación de la ONU ({e_ub})." if e_ub else ""
    return vc._ir(f"{BASE}/{vid}", ok="Datos del servicio guardados." + aviso)


@r.post(BASE + "/{vid:int}/gps")
async def gps(request: Request, vid: int):
    """Guarda solo la ubicación apenas el GPS llega a la precisión pedida (Julio, 07/12), sin esperar el botón Guardar."""
    from fastapi.responses import JSONResponse
    form = await request.form()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return JSONResponse({"ok": False, "error": "Ese trabajo no está asignado a ti"})
    if v["estado"] not in ("en_curso", "asignada", "reprogramada"):
        return JSONResponse({"ok": False, "error": "Este trabajo ya no está abierto"})
    servicios = _servicios(int(v["cliente_id"] or 0))
    if not servicios:
        return JSONResponse({"ok": False, "error": "Aún no hay servicio (falta Aceptar instalación)"})
    sid = int(form.get("servicio_id") or 0)
    s = _elegido(v, servicios, sid)
    if not s:
        return JSONResponse({"ok": False, "error": SIN_SERVICIO})
    try:
        coord = _coord(form.get("ubicacion"))
        prec = int(float(form.get("gps_precision") or 0)) or None
    except (ValueError, TypeError):
        return JSONResponse({"ok": False, "error": "Ubicación no válida"})
    if not coord:
        return JSONResponse({"ok": False, "error": "Ubicación no válida"})
    with engine.begin() as c:
        c.execute(text("UPDATE tblservicios SET coordenadas=:co WHERE id=:s AND idcliente=:c"), {"co": coord, "s": s["id"], "c": v["cliente_id"]})
        c.execute(text("UPDATE iw_erp_ventas SET servicio_id=:s, coordenadas=:co, gps_precision=:p, actualizado=NOW() WHERE id=:i"),
                  {"s": s["id"], "co": coord, "p": prec, "i": vid})
        if str(s.get("coordenadas") or "") != coord:
            vc._log(c, vid, vc._op(request), "", f"Servicio Nº {s['id']}: ubicación GPS guardada sola" + (f" (±{prec} m)" if prec else ""))
    e_ub = _ubicacion_olt(request, v, s, coord)
    return JSONResponse({"ok": True, "olt": e_ub})


@r.post(BASE + "/{vid:int}/instalada")
def instalada(request: Request, vid: int):
    _listo()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return vc._ir(BASE, error="Ese trabajo no está asignado a ti")
    try:
        if not v["cliente_id"]:
            raise ValueError("Falta que el operador asigne los recursos (Aceptar instalación)")
        s = _servicio_de(v, _servicios(int(v["cliente_id"])))
        if not s and v.get("tipo") in vc.PARA_CLIENTES:
            raise ValueError(SIN_SERVICIO)
        if not s or "," not in (s["coordenadas"] or ""):
            raise ValueError("Guarda primero la ubicación GPS del servicio")
        if not v.get("gps_precision"):  # la del vendedor viene precargada: exigir que el técnico la tome en el sitio (Julio 07/12)
            raise ValueError("Toma la ubicación GPS junto al equipo con el botón «Tomar»: la que figura es la del vendedor")
        vc._paso(vid, ("en_curso",), vc._op(request), "instalada", "Instalación confirmada por el técnico",
                 {"instalado": datetime.now(), "motivo": "", "servicio_id": int(s["id"])})
        with engine.begin() as c:
            c.execute(text("UPDATE tblservicios SET instalado=:d WHERE id=:s AND (instalado IS NULL OR instalado<'1971-01-01')"),
                      {"d": date.today(), "s": s["id"]})
    except ValueError as e:
        return vc._ir(f"{BASE}/{vid}", error=str(e))
    from . import series_uso
    series_uso.instalar(s.get("onu_sn") or "", "venta", vid, int(v["cliente_id"]), v.get("nombre") or "", vc._op(request))
    from . import notificar  # bienvenida (Mensajeria › Configuración de mensajes)
    notificar.notificar_async("bienvenida", int(v["cliente_id"]), ref=f"venta{vid}")
    return vc._ir(BASE, ok=f"Trabajo Nº {vid} confirmado como instalado")



_AUTORIZANDO: dict = {}  # serie -> hora de inicio (un solo proceso uvicorn)


def _autorizada_reciente(sn: str) -> str:
    """Evita autorizar dos veces la misma serie (Julio 07/12: el 2º intento pidió a la OLT otro ID con la misma serie y cortó):
    la OLT tarda en listar una ONU recién autorizada y mientras tanto sigue apareciendo como pendiente."""
    import time
    if time.time() - _AUTORIZANDO.get(sn, 0) < 120:
        return "Esa ONU se está autorizando en este momento: espera la respuesta"
    try:
        mins = valor("SELECT TIMESTAMPDIFF(SECOND, creado, NOW()) FROM iw_onu_vinculo WHERE sn=:s AND metodo='api' "
                     "AND creado > NOW() - INTERVAL 2 MINUTE", s=sn)
    except Exception:  # noqa: BLE001  (tabla aún no creada)
        mins = None
    if mins is not None:
        return (f"Esa ONU ya se autorizó hace {max(1, int(mins) // 60)} min. La OLT tarda un poco en mostrarla: "
                "espera un minuto y pulsa Validar (no la autorices otra vez)")
    return ""


@r.get(BASE + "/{vid:int}/onu.json")
def onu_validar(request: Request, vid: int, sn: str = ""):
    """Valida la serie escaneada contra InventaOLT (solo lectura): ¿la ONU ya está en la OLT? ¿a quién está asociada?"""
    from fastapi.responses import JSONResponse
    from . import olt
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return JSONResponse({"ok": False, "error": "Ese trabajo no está asignado a ti"})
    sn = "".join(ch for ch in (sn or "").upper() if ch.isalnum())
    if len(sn) < 8:
        return JSONResponse({"ok": False, "error": "La serie es muy corta: revisa el código escaneado"})
    try:
        onus = olt.datos(forzar=True)["onus"]
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"No se pudo consultar InventaOLT: {e}"})
    o = next((x for x in onus if (x.get("sn") or "").strip().upper().replace("-", "") == sn), None)
    if not o:
        try:
            sug = olt.sugerencia_autorizar(sn)
        except Exception as e:  # noqa: BLE001
            sug, err = None, str(e)
        else:
            err = ""
        rec = _autorizada_reciente(sn) if sug else ""
        if rec:
            return JSONResponse({"ok": True, "sn": sn, "en_olt": False, "pendiente": False, "texto": rec})
        if sug:
            sv = _datos_autorizar(v)
            aviso = ""
            if sv and sug.get("router_habitual") and int(sv.get("nodo") or 0) and int(sv["nodo"]) != int(sug["router_habitual"]):
                rh = valor("SELECT nodo FROM server WHERE id=:i", i=int(sug["router_habitual"])) or ""
                ra = valor("SELECT nodo FROM server WHERE id=:i", i=int(sv["nodo"])) or ""
                aviso = (f"Ojo: los clientes de {sug['olt']} {sug['puerto']} navegan por el router {rh}, pero el PPPoE de este servicio "
                         f"está en {ra}. Pide a la oficina que corrija el router del servicio antes de autorizar.")
            return JSONResponse({"ok": True, "sn": sn, "en_olt": False, "pendiente": True, **sug, "servicio": sv, "aviso": aviso,
                                 "texto": f"ONU detectada sin autorizar en {sug['olt']} puerto {sug['puerto']}. Revisa los datos y pulsa Autorizar en InventaOLT."})
        try:
            pend = olt.pendientes()
        except Exception:  # noqa: BLE001
            pend = []
        return JSONResponse({"ok": True, "sn": sn, "en_olt": False, "pendiente": False, "pendientes": pend,
                             "texto": "Esta ONU no está autorizada ni aparece como pendiente en ninguna OLT: revisa que esté conectada y encendida "
                                      "(o que la serie sea la GPON SN, no la MAC). Si es una de las pendientes de abajo, elígela." + (f" ({err})" if err else "")})
    mio = int(o.get("idcliente") or 0) == int(v.get("cliente_id") or 0) and o.get("idcliente")
    return JSONResponse({"ok": True, "sn": sn, "en_olt": True, "estado": o.get("estado"), "senal": o.get("senal"),
                         "olt": o.get("olt") or o.get("olt_nombre"), "puerto": o.get("puerto") or o.get("pon"),
                         "pppoe": o.get("pppoe"), "cliente": o.get("cliente"), "mio": bool(mio),
                         "tipo_distinto": bool(o.get("tipo_distinto")), "modelo_detectado": o.get("modelo_detectado") or "", "tipo": o.get("tipo") or "",
                         "texto": ("Ya está en InventaOLT y asociada a este cliente." if mio else
                                   f"Ya está en InventaOLT{(' asociada a ' + o['cliente']) if o.get('cliente') else ''}: revisa que sea la serie correcta.")})


def _datos_autorizar(v) -> dict | None:
    """PPPoE, clave y velocidad del servicio de la venta (lo que InventaOLT pone en la ONU)."""
    if not v.get("cliente_id"):
        return None
    s = _servicio_de(v, _servicios(int(v["cliente_id"])))
    if not s:
        return None
    x = fila("SELECT s.id, s.nodo, s.pppuser, s.ppppass, s.coordenadas, p.plan, p.velocidad, u.nombre FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente "
             "LEFT JOIN perfiles p ON p.id=s.idperfil WHERE s.id=:i", i=int(s["id"])) or {}
    baja = str(x.get("velocidad") or "0/0").split("/")[-1].strip().upper()
    try:
        mbps = int(float(baja.rstrip("KMG") or 0) * {"K": 0.001, "M": 1, "G": 1000}.get(baja[-1:], 0.000001))
    except ValueError:
        mbps = 0
    return {"id": int(x["id"]), "nodo": int(x.get("nodo") or 0), "pppoe": x.get("pppuser") or "", "plan": x.get("plan") or "", "plan_mbps": mbps, "nombre": x.get("nombre") or "",
            "coordenadas": x.get("coordenadas") or "", "_clave": x.get("ppppass") or ""}


@r.post(BASE + "/{vid:int}/onu/autorizar")
async def onu_autorizar(request: Request, vid: int):
    """Autoriza la ONU escaneada en InventaOLT con el PPPoE del servicio (POST /api/v1/autorizar de InventaOLT: el mismo proceso
    que su pantalla, incluye pon-onu-mng con el PPPoE). Los datos de OLT/puerto/ID se recalculan aquí, no se confía en el navegador."""
    from fastapi.responses import JSONResponse
    from . import olt
    form = await request.form()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return JSONResponse({"ok": False, "error": "Ese trabajo no está asignado a ti"})
    if v["estado"] != "en_curso":
        return JSONResponse({"ok": False, "error": "Primero pulsa Iniciar instalación"})
    sn = "".join(ch for ch in str(form.get("sn") or "").upper() if ch.isalnum())
    sv = _datos_autorizar(v)
    if not sv or not sv["pppoe"]:
        return JSONResponse({"ok": False, "error": "El servicio aún no tiene usuario PPPoE: falta que la oficina asigne los recursos"})
    if not sv["plan_mbps"]:
        return JSONResponse({"ok": False, "error": f"No se pudo leer la velocidad del plan {sv['plan']}"})
    import time
    rec = _autorizada_reciente(sn)
    if rec:
        return JSONResponse({"ok": False, "error": rec})
    _AUTORIZANDO[sn] = time.time()
    try:
        sug = olt.sugerencia_autorizar(sn)
        if not sug:
            ya = olt.ya_en_olt(sn)
            if ya:  # un intento anterior sí la autorizó (aunque respondiera error): no reautorizar, solo vincular
                olt.registrar(sn, sv["id"], "INTERNET", vc._op(request), "api")
                return JSONResponse({"ok": True, "aviso": "", "texto": f"Esta ONU ya está autorizada en {ya.get('olt') or ''} {ya.get('puerto') or ''}:{ya.get('onu_id') or ''}. "
                                     "No la vuelvas a autorizar: ya quedó vinculada a este cliente. Pulsa validar para ver su estado."})
            return JSONResponse({"ok": False, "error": "Esa ONU ya no aparece como pendiente en ninguna OLT: vuelve a validar"})
        tipo = str(form.get("tipo") or sug["tipo"] or "").strip()
        vlan = str(form.get("vlan") or sug["vlan"] or "").strip()
        if not tipo:
            return JSONResponse({"ok": False, "error": "La OLT no reconoce el modelo: elige el tipo de ONU según la etiqueta del equipo"})
        if not vlan or not sug["onu_id"]:
            return JSONResponse({"ok": False, "error": "Falta la VLAN o no hay ID libre en el puerto"})
        r_ = olt._post("/api/v1/autorizar", {
            "olt_id": sug["olt_id"], "puerto": sug["puerto"], "onu_id": sug["onu_id"], "sn": sn, "tipo": tipo, "vlan": vlan,
            "nombre": sv["pppoe"].split("@")[0], "descripcion": sv["nombre"][:60], "plan_mbps": sv["plan_mbps"], "modo": "router",
            "pppoe_usuario": sv["pppoe"], "pppoe_clave": sv["_clave"], "id_externo": sv["id"]})
    except Exception as e:  # noqa: BLE001
        crud.log(int(v["cliente_id"]), vc._op(request), f"Autorizar ONU {sn} en InventaOLT: ERROR {e}")
        # el error pudo llegar después de crearla en la OLT (18/12: HTTP 500 al guardar): se consulta antes de decir que falló
        try:
            ya = olt.ya_en_olt(sn)
        except Exception:  # noqa: BLE001
            ya = None
        if ya:
            olt.registrar(sn, sv["id"], "INTERNET", vc._op(request), "api")
            return JSONResponse({"ok": True, "aviso": str(e), "texto": f"InventaOLT respondió con error ({e}), pero la ONU sí quedó autorizada en "
                                 f"{ya.get('olt') or ''} {ya.get('puerto') or ''}:{ya.get('onu_id') or ''}. NO la vuelvas a autorizar; pulsa validar para ver su estado."})
        return JSONResponse({"ok": False, "error": f"{e}. No reintentes todavía: pulsa validar en un minuto para ver si quedó autorizada, "
                                                   "y si no aparece avisa a la oficina."})
    finally:
        _AUTORIZANDO.pop(sn, None)
    if isinstance(r_, dict) and r_.get("resultado") == "revertida":  # todo o nada: InventaOLT la borró sola y vuelve a pendiente
        td = str(r_.get("tipo_detectado") or "")
        mot = str(r_.get("motivo") or r_.get("error") or "")
        crud.log(int(v["cliente_id"]), vc._op(request), f"Autorizar ONU {sn} en InventaOLT: revertida ({mot[:200]})" + (f"; modelo real {td}" if td else ""))
        return JSONResponse({"ok": False, "revertida": True, "tipo_detectado": td,
                             "error": ("La ONU se borró sola de la OLT porque " + (f"el modelo real es {td}, no {tipo}" if td and td != tipo else f"falló: {mot[:200]}")
                                       + ". Espera 1 o 2 minutos, pulsa validar y vuelve a autorizar" + (f" eligiendo {td}" if td and td != tipo else "") + ".")})
    if isinstance(r_, dict) and r_.get("resultado") == "a_medias":
        crud.log(int(v["cliente_id"]), vc._op(request), f"Autorizar ONU {sn} en InventaOLT: A MEDIAS {r_.get('posicion') or ''} {str(r_.get('error') or '')[:200]}")
        return JSONResponse({"ok": False, "a_medias": True,
                             "error": f"La ONU quedó a medias en la OLT ({r_.get('posicion') or ''}) y no se pudo borrar sola. NO reintentes: avisa a la oficina."})
    if isinstance(r_, dict):  # rechazo por señal baja: InventaOLT autoriza y luego la elimina, pero responde ok=true con un aviso
        aud = r_.get("auditoria") or r_.get("auditorias") or []
        aud = aud if isinstance(aud, list) else [aud]
        av = str(r_.get("aviso") or "")
        if any(isinstance(x, dict) and str(x.get("accion") or "").lower() == "eliminar" for x in aud) or \
                any(w in av.lower() for w in ("se eliminó", "se elimino", "rechaz")):
            crud.log(int(v["cliente_id"]), vc._op(request), f"Autorizar ONU {sn} en InventaOLT: rechazada ({av[:200]})")
            return JSONResponse({"ok": False, "error": av or "InventaOLT rechazó la ONU (señal baja) y la eliminó: revisa la fibra y vuelve a intentar"})
    if isinstance(r_, dict) and (r_.get("ok") is False or r_.get("error")):
        crud.log(int(v["cliente_id"]), vc._op(request), f"Autorizar ONU {sn} en InventaOLT: rechazada {r_.get('error') or r_}")
        return JSONResponse({"ok": False, "error": str(r_.get("error") or r_.get("aviso") or r_.get("mensaje") or "InventaOLT rechazó la autorización")})
    olt.registrar(sn, sv["id"], "INTERNET", vc._op(request), "api")
    # ubicación del servicio a la ficha de la ONU en InventaOLT (no toca la OLT; así no cambia la descripción escrita en la OLT)
    e_ub = olt.ubicacion(sug["olt_id"], sug["puerto"], sug["onu_id"], sv.get("coordenadas"), olt.datos_ficha(sv["id"])) if "," in (sv.get("coordenadas") or "") else ""
    if e_ub:
        crud.log(int(v["cliente_id"]), vc._op(request), f"ONU {sn}: no se pudo poner la ubicación en InventaOLT ({e_ub[:150]})")
    crud.log(int(v["cliente_id"]), vc._op(request),
             f"ONU {sn} autorizada en InventaOLT ({sug['olt']} {sug['puerto']}:{sug['onu_id']}, tipo {tipo}, VLAN {vlan}, PPPoE {sv['pppoe']})")
    av = str(r_.get("aviso") or "") if isinstance(r_, dict) else ""  # p. ej. señal bajo el límite pero no se pudo eliminar
    return JSONResponse({"ok": True, "texto": f"ONU autorizada en {sug['olt']} {sug['puerto']}:{sug['onu_id']} con PPPoE {sv['pppoe']}. "
                                              + (f"ATENCIÓN: {av} " if av else "") + "Espera un minuto y pulsa validar para ver que esté en línea con señal.",
                         "aviso": av})


@r.post(BASE + "/{vid:int}/cancelar")
async def cancelar(request: Request, vid: int):
    """Cancelar instalación (Julio, 07/12): el técnico la devuelve a la bandeja del operador con el motivo;
    la oficina decide si la reasigna o la anula (el técnico no anula ventas)."""
    _listo()
    form = await request.form()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return vc._ir(BASE, error="Ese trabajo no está asignado a ti")
    try:
        motivo = " ".join((form.get("motivo") or "").split())[:255]
        if not motivo:
            raise ValueError("Escribe el motivo de la cancelación")
        vc._paso(vid, vc.AGENDA, vc._op(request), "preventa", f"Instalación cancelada por el técnico: {motivo}. Vuelve a la bandeja del operador",
                 {"motivo": f"Cancelada por el técnico: {motivo}"},
                 inst={"notas": vc._latin(f"Cancelada por el técnico: {motivo}")})
        if v["instalacion_id"]:  # sin esto, la sincronización la devolvía al mismo técnico (preventa + técnico en Instalaciones = asignada)
            with engine.begin() as c:
                c.execute(text("UPDATE instalaciones SET idtecnico=0 WHERE id=:i"), {"i": int(v["instalacion_id"])})
    except ValueError as e:
        return vc._ir(f"{BASE}/{vid}", error=str(e))
    return vc._ir(BASE, ok="Instalación cancelada: vuelve a la bandeja del operador")


# ---------------------------------------------------------------- cambios el mismo día (Julio 07/12)
def _mismo_dia(v) -> bool:
    ins = v.get("instalado")
    return v["estado"] == "instalada" and bool(ins) and ins.date() == date.today()


def _onu_de_venta(v):
    """Servicio de la venta y su ONU actual en InventaOLT (por la serie anotada en el servicio)."""
    from . import ordenes
    if not v["cliente_id"]:
        return None, None
    s = _servicio_de(v, _servicios(int(v["cliente_id"])))
    if not s or not (s.get("onu_sn") or "").strip():
        return s, None
    act = ordenes.estado_onu(s["onu_sn"])
    return s, (act if act.get("puerto") else None)


@r.get(BASE + "/{vid:int}/equipo.json")
def equipo_json(request: Request, vid: int):
    """Para «Reemplazar ONU» en la instalación: la ONU actual del servicio y los tipos de ONU de InventaOLT."""
    from fastapi.responses import JSONResponse
    from . import olt
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return JSONResponse({"ok": False, "error": "Ese trabajo no está asignado a ti"})
    try:
        s, act = _onu_de_venta(v)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"No se pudo consultar InventaOLT: {e}"})
    if not act:
        return JSONResponse({"ok": False, "error": "La ONU de este servicio no aparece autorizada en InventaOLT: autorízala primero"})
    try:
        tipos = sorted({str(x.get("nombre")) for x in (olt._get("/api/v1/tipos_onu") or []) if x.get("nombre")})
    except Exception:  # noqa: BLE001
        tipos = []
    return JSONResponse({"ok": True, "tipos": tipos,
                         "actual": {**{k: act.get(k) for k in ("sn", "olt", "puerto", "onu_id", "tipo", "estado", "senal")}, "pppoe_olt": act.get("pppoe_olt")}})


_REEMPLAZANDO: dict = {}


def _reemplazo(v, sn: str, tipo: str, motivo: str, nota: str, op: int, por: str = "") -> tuple[bool, str]:
    """Pone la ONU nueva en el lugar de la del servicio de la venta (misma OLT/puerto/ID, mismo PPPoE y configuración)
    con POST /api/v1/onu/cambio accion=reemplazar de InventaOLT. Devuelve (ok, texto o error)."""
    import time as _t
    from . import olt, ordenes
    vid, cid = int(v["id"]), int(v["cliente_id"] or 0)
    if len(sn) < 8:
        return False, "Escanea o escribe la serie de la ONU nueva"
    if motivo not in ordenes.MOTIVOS_CAMBIO:
        return False, "Elige el motivo del cambio"
    if motivo == "otro" and not nota:
        return False, "Escribe el motivo del cambio"
    if _t.time() - _REEMPLAZANDO.get(vid, 0) < 120:
        return False, "El reemplazo ya se está haciendo: espera la respuesta"
    _REEMPLAZANDO[vid] = _t.time()
    try:
        s, act = _onu_de_venta(v)
        if not act:
            return False, "La ONU de este servicio no aparece autorizada en InventaOLT"
        if act["sn"].upper().replace("-", "") == sn:
            return False, "Esa es la serie de la ONU actual: escanea la nueva"
        if act.get("pppoe_olt") is False:  # lo de PIMENTEL: sin PPPoE en la OLT, la nueva quedaría sin internet
            return False, ("La ONU actual no tiene el PPPoE guardado en la OLT: el reemplazo la dejaría sin internet. "
                           "Revísalo en InventaOLT antes de cambiar")
        tipo = (tipo or act.get("tipo") or "").strip()
        r_ = olt._post("/api/v1/onu/cambio", {"olt": act["olt_id"], "olt_id": act["olt_id"], "puerto": act["puerto"], "onu_id": act["onu_id"],
                                              "onu": f"{act['puerto']}:{act['onu_id']}", "accion": "reemplazar", "sn": sn, "tipo": tipo})
    except Exception as e:  # noqa: BLE001
        crud.log(cid, op, f"Venta ERP Nº {vid}: reemplazo de ONU por {sn} con ERROR {str(e)[:200]}")
        return False, str(e)
    finally:
        _REEMPLAZANDO.pop(vid, None)
    if isinstance(r_, dict) and (r_.get("ok") is False or r_.get("resultado") == "error" or r_.get("error")):
        err = str(r_.get("error") or r_.get("aviso") or "InventaOLT no hizo el reemplazo")
        crud.log(cid, op, f"Venta ERP Nº {vid}: reemplazo de ONU por {sn} rechazado: {err[:200]}")
        return False, err
    aviso = str(r_.get("aviso") or "") if isinstance(r_, dict) else ""
    viejo = act["sn"].upper().replace("-", "")
    lugar = f"{act.get('olt') or ''} {act['puerto']}:{act['onu_id']}".strip()
    txt = (f"ONU reemplazada{por}: {viejo} ({act.get('tipo') or '?'}) -> {sn} ({tipo or '?'}) en {lugar}. "
           f"Motivo: {ordenes.MOTIVOS_CAMBIO[motivo]}" + (f". Nota: {nota}" if nota else "") + (f". Aviso InventaOLT: {aviso}" if aviso else ""))
    with engine.begin() as c:
        c.execute(text("UPDATE tblservicios SET onu_sn=:n WHERE id=:s"), {"n": sn, "s": s["id"]})
        c.execute(text("DELETE FROM iw_onu_vinculo WHERE sn=:v"), {"v": viejo})
        vc._log(c, vid, op, "", txt[:500])
    olt.registrar(sn, int(s["id"]), "INTERNET", op, "api")
    from . import series_uso
    series_uso.deshacer(viejo, "venta", vid, op, f"Se reemplazó por {sn}")
    series_uso.instalar(sn, "venta", vid, cid, v.get("nombre") or "", op)
    crud.log(cid, op, f"Venta ERP Nº {vid}: {txt}"[:500])
    return True, txt


@r.post(BASE + "/{vid:int}/onu/reemplazar")
async def onu_reemplazar(request: Request, vid: int):
    """Reemplazar la ONU durante la instalación (vino malograda, etc.), con la venta en curso.
    Ya instalada, el técnico solo lo SOLICITA y la oficina lo autoriza (Julio 07/12)."""
    from fastapi.responses import JSONResponse
    form = await request.form()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return JSONResponse({"ok": False, "error": "Ese trabajo no está asignado a ti"})
    if v["estado"] != "en_curso":
        return JSONResponse({"ok": False, "error": "Con la instalación completada, el cambio de ONU se solicita y lo autoriza la oficina"})
    sn = "".join(ch for ch in str(form.get("sn") or "").upper() if ch.isalnum())
    ok, t = _reemplazo(v, sn, str(form.get("tipo") or ""), str(form.get("motivo") or ""),
                       " ".join(str(form.get("nota") or "").split())[:300], vc._op(request), " en la instalación")
    if not ok:
        return JSONResponse({"ok": False, "error": t})
    return JSONResponse({"ok": True, "sn": sn, "texto": t + ". Espera un minuto y pulsa Validar para ver que esté en línea; si cambió el WiFi, corrígelo."})


# ---------------------------------------------------------------- solicitudes con la instalación ya completada (Julio 07/12)
# El técnico pide reemplazar la ONU o cancelar la instalación (eliminar la ONU); queda en la bandeja de la oficina
# (ERP › Coordinación › Solicitudes del técnico), que la autoriza (la instalación vuelve a En curso y el técnico
# rehace el paso) o la rechaza con una respuesta.
SOL_TIPOS = {"reemplazar": "Reemplazar ONU", "cancelar": "Cancelar instalación / eliminar ONU"}
SOL_ESTADOS = {"pendiente": ("Por autorizar", "#f59c1a"), "aprobada": ("Autorizada", "#00acac"),
               "rechazada": ("Rechazada", "#ff5b57"), "error": ("Autorizada con error", "#e05545")}


@una_vez
def tablas_sol():
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_erp_solicitudes (id INT AUTO_INCREMENT PRIMARY KEY, venta_id INT NOT NULL, "
            "tipo VARCHAR(20) NOT NULL, sn_nueva VARCHAR(40) NOT NULL DEFAULT '', tipo_onu VARCHAR(60) NOT NULL DEFAULT '', "
            "motivo VARCHAR(20) NOT NULL DEFAULT '', nota VARCHAR(300) NOT NULL DEFAULT '', retirada TINYINT NOT NULL DEFAULT 0, "
            "onu_actual VARCHAR(120) NOT NULL DEFAULT '', estado VARCHAR(12) NOT NULL DEFAULT 'pendiente', "
            "solicitado_por INT NOT NULL DEFAULT 0, creado DATETIME NOT NULL, resuelto_por INT NOT NULL DEFAULT 0, resuelto DATETIME NULL, "
            "respuesta VARCHAR(600) NOT NULL DEFAULT '', KEY (venta_id), KEY (estado)) DEFAULT CHARSET=utf8mb4"))


def solicitudes_de(vid: int) -> list[dict]:
    tablas_sol()
    out = []
    for x in filas("SELECT s.*, l.nombre nres FROM iw_erp_solicitudes s LEFT JOIN login l ON l.id=s.resuelto_por WHERE s.venta_id=:v ORDER BY s.id DESC", v=vid):
        x["tipo_txt"] = SOL_TIPOS.get(x["tipo"], x["tipo"])
        x["estado_txt"], x["color"] = SOL_ESTADOS.get(x["estado"], (x["estado"], "#8a96a3"))
        out.append(x)
    return out


@r.post(BASE + "/{vid:int}/solicitar")
async def solicitar(request: Request, vid: int):
    from . import ordenes
    tablas_sol()
    form = await request.form()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return vc._ir(BASE, error="Ese trabajo no está asignado a ti")
    try:
        if not _mismo_dia(v):
            raise ValueError("Con la instalación completada solo se solicita el mismo día; después, la oficina")
        tipo = str(form.get("tipo") or "")
        if tipo not in SOL_TIPOS:
            raise ValueError("Elige qué solicitas")
        if valor("SELECT COUNT(*) FROM iw_erp_solicitudes WHERE venta_id=:v AND estado='pendiente'", v=vid):
            raise ValueError("Ya hay una solicitud esperando autorización de la oficina")
        nota = " ".join(str(form.get("nota") or "").split())[:300]
        d = {"venta_id": vid, "tipo": tipo, "nota": nota, "solicitado_por": vc._op(request), "creado": datetime.now(), "estado": "pendiente"}
        try:
            _s, act = _onu_de_venta(v)
        except Exception:  # noqa: BLE001
            act = None
        if act:
            d["onu_actual"] = f"{act['sn']} · {act.get('tipo') or ''} · {act.get('olt') or ''} {act['puerto']}:{act['onu_id']}"[:120]
        if tipo == "reemplazar":
            d["sn_nueva"] = "".join(ch for ch in str(form.get("sn") or "").upper() if ch.isalnum())[:40]
            d["tipo_onu"] = str(form.get("tipo_onu") or "")[:60]
            d["motivo"] = str(form.get("motivo") or "")
            if len(d["sn_nueva"]) < 8:
                raise ValueError("Escanea o escribe la serie de la ONU nueva")
            if d["motivo"] not in ordenes.MOTIVOS_CAMBIO:
                raise ValueError("Elige el motivo del cambio")
            if d["motivo"] == "otro" and not nota:
                raise ValueError("Escribe el motivo del cambio")
            if not act:
                raise ValueError("La ONU de este servicio no aparece autorizada en InventaOLT")
            txt = f"Solicitud a la oficina: reemplazar la ONU {act['sn']} por {d['sn_nueva']} ({ordenes.MOTIVOS_CAMBIO[d['motivo']]})"
        else:
            if not nota:
                raise ValueError("Escribe el motivo de la cancelación")
            d["retirada"] = 1 if form.get("retirada") else 0
            txt = f"Solicitud a la oficina: cancelar la instalación y eliminar la ONU. Motivo: {nota}. Equipo retirado: {'sí' if d['retirada'] else 'no'}"
        with engine.begin() as c:
            c.execute(text(f"INSERT INTO iw_erp_solicitudes ({', '.join(d)}) VALUES ({', '.join(':' + k for k in d)})"), d)
            vc._log(c, vid, vc._op(request), "", txt[:500])
    except ValueError as e:
        return vc._ir(f"{BASE}/{vid}", error=str(e))
    return vc._ir(f"{BASE}/{vid}", ok="Solicitud enviada: la oficina la autoriza en ERP › Solicitudes del técnico")


SOL = "/erp/solicitudes"


@r.get(SOL)
def bandeja_sol(request: Request, ver: str = "pendientes"):
    tablas_sol()
    w = "s.estado='pendiente'" if ver == "pendientes" else "s.creado >= DATE_SUB(NOW(), INTERVAL 60 DAY)"
    rows = filas("SELECT s.*, v.nombre, v.cliente_id, v.estado vestado, ls.nombre nsol, lr.nombre nres FROM iw_erp_solicitudes s "
                 "JOIN iw_erp_ventas v ON v.id=s.venta_id LEFT JOIN login ls ON ls.id=s.solicitado_por LEFT JOIN login lr ON lr.id=s.resuelto_por "
                 f"WHERE {w} ORDER BY s.estado='pendiente' DESC, s.id DESC LIMIT 300")
    from . import ordenes
    for x in rows:
        x["tipo_txt"] = SOL_TIPOS.get(x["tipo"], x["tipo"])
        x["estado_txt"], x["color"] = SOL_ESTADOS.get(x["estado"], (x["estado"], "#8a96a3"))
        x["motivo_txt"] = ordenes.MOTIVOS_CAMBIO.get(x["motivo"], "")
    npend = valor("SELECT COUNT(*) FROM iw_erp_solicitudes WHERE estado='pendiente'") or 0
    return vc._pagina(request, "erp_solicitudes.html", titulo="Solicitudes del técnico", rows=rows, ver=ver, npend=npend)


@r.post(SOL + "/{sid:int}/aprobar")
def aprobar_sol(request: Request, sid: int):
    tablas_sol()
    sol = fila("SELECT * FROM iw_erp_solicitudes WHERE id=:i", i=sid)
    if not sol or sol["estado"] != "pendiente":
        return vc._ir(SOL, error="Esa solicitud ya fue atendida")
    v = vc._venta(int(sol["venta_id"]))
    op = vc._op(request)
    if not v or v["estado"] != "instalada":
        return vc._ir(SOL, error="La venta ya no está instalada: rechaza la solicitud")
    with engine.begin() as c:  # se toma la solicitud para que no se atienda dos veces
        if not c.execute(text("UPDATE iw_erp_solicitudes SET estado='aprobada', resuelto_por=:o, resuelto=NOW() WHERE id=:i AND estado='pendiente'"),
                         {"o": op, "i": sid}).rowcount:
            return vc._ir(SOL, error="Esa solicitud ya fue atendida")
    # Julio 07/12: autorizar = la instalación vuelve a «En curso» y el técnico rehace el paso él mismo
    # (reemplaza la ONU y vuelve a completar, o la cancela y pasa a la bandeja del operador)
    que = ("reemplazar la ONU" + (f" por {sol['sn_nueva']}" if sol["sn_nueva"] else "") + " y volver a completar"
           if sol["tipo"] == "reemplazar" else "cancelarla con «Cancelar instalación» (vuelve a la bandeja del operador)")
    t = f"Solicitud autorizada por la oficina: la instalación vuelve a En curso para que el técnico pueda {que}"
    try:
        vc._paso(int(v["id"]), ("instalada",), op, "en_curso", t[:500])
    except ValueError as e:
        with engine.begin() as c:
            c.execute(text("UPDATE iw_erp_solicitudes SET estado='error', respuesta=:r WHERE id=:i"), {"r": str(e)[:600], "i": sid})
        return vc._ir(SOL, error=f"Solicitud Nº {sid}: {e}")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_erp_solicitudes SET respuesta=:r WHERE id=:i"), {"r": t[:600], "i": sid})
    if v["cliente_id"]:
        crud.log(int(v["cliente_id"]), op, f"Venta ERP Nº {v['id']}: {t}"[:500])
    return vc._ir(SOL, ok=f"Solicitud Nº {sid} autorizada: la venta Nº {v['id']} volvió a En curso para el técnico")


@r.post(SOL + "/{sid:int}/rechazar")
async def rechazar_sol(request: Request, sid: int):
    tablas_sol()
    form = await request.form()
    resp = " ".join(str(form.get("respuesta") or "").split())[:300]
    sol = fila("SELECT * FROM iw_erp_solicitudes WHERE id=:i", i=sid)
    if not sol or sol["estado"] != "pendiente":
        return vc._ir(SOL, error="Esa solicitud ya fue atendida")
    if not resp:
        return vc._ir(SOL, error="Escribe por qué la rechazas")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_erp_solicitudes SET estado='rechazada', resuelto_por=:o, resuelto=NOW(), respuesta=:r WHERE id=:i AND estado='pendiente'"),
                  {"o": vc._op(request), "r": resp, "i": sid})
        vc._log(c, int(sol["venta_id"]), vc._op(request), "", f"Solicitud rechazada por la oficina ({SOL_TIPOS.get(sol['tipo'])}): {resp}"[:500])
    return vc._ir(SOL, ok=f"Solicitud Nº {sid} rechazada")


@r.post(BASE + "/{vid:int}/reprogramar")
async def reprogramar(request: Request, vid: int):
    """No se pudo: nueva fecha con motivo (la oficina decide si se anula)."""
    _listo()
    form = await request.form()
    v = vc._venta(vid)
    if not v or not _es_mia(request, v):
        return vc._ir(BASE, error="Ese trabajo no está asignado a ti")
    try:
        motivo = " ".join((form.get("motivo") or "").split())[:255]
        if not motivo:
            raise ValueError("Escribe el motivo")
        fp, franja = vc._programa(form)
        vc._paso(vid, vc.AGENDA, vc._op(request), "reprogramada",
                 f"No se pudo instalar: {motivo}. Nueva fecha {fp:%d/%m/%Y} " + ({"manana": "mañana", "tarde": "tarde"}.get(franja) or f"{fp:%H:%M}"),
                 {"fecha_prog": fp, "prog_franja": franja, "motivo": motivo}, inst={"fecha_instalacion": fp})
    except ValueError as e:
        return vc._ir(f"{BASE}/{vid}", error=str(e))
    return vc._ir(BASE, ok="Reprogramada")


@r.get(BASE + "/pendientes.json")
def pendientes_json(request: Request):
    """Series de ONU pendientes de autorizar en las OLT, para marcar en el escáner cuál está esperando: {SN: "OLT puerto"}."""
    from fastapi.responses import JSONResponse
    from . import olt
    try:
        return JSONResponse({p["sn"]: f"{p['olt']} {p['puerto']}".strip() for p in olt.pendientes()})
    except Exception:  # noqa: BLE001
        return JSONResponse({})
