"""Métodos de la API MikroWISP v1.1 que faltaban, con los MISMOS nombres, parámetros y respuestas
(referencia: https://docs.mikrosystem.net/llms.txt › API). Se registran en api.METODOS.

Igual que el resto de la API de InventaWISP: lo que toca los MikroTik pasa por provision (solo si el router está
autorizado para escritura) y lo de SmartOLT se lee/registra contra InventaOLT.
"""
import json
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from . import crud
from .db import engine, fila, filas, valor


def _r(code="200", **d):
    from fastapi.responses import JSONResponse
    return JSONResponse({"code": str(code), **d})


def _e(msg, code="400"):
    from fastapi.responses import JSONResponse
    return JSONResponse({"code": str(code), "mensaje": msg})


def _s(v):
    return str(v) if isinstance(v, (date, datetime, Decimal)) else v


def _soles(v):
    return f"S/. {Decimal(v or 0):,.2f}"


def _lim(d, defecto=25):
    try:
        return max(1, min(int(d.get("limit") or defecto), 5000))
    except (TypeError, ValueError):
        return defecto


# ---------------------------------------------------------------- facturación
def create_invoice_libre(d, op):
    cid = int(d["id_cliente"])
    if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
        return _e("Cliente no encontrado")
    items = d.get("items") or []
    if not items:
        return _e("Indica al menos un ítem")
    emit = (d.get("fecha_emitido") or date.today().isoformat())[:10]
    venc = (d.get("fecha_vencimiento") or emit)[:10]
    sub = imp = Decimal(0)
    lineas = []
    for it in items:
        cant = Decimal(str(it.get("cantidad") or 1))
        precio = Decimal(str(it["precio"]))
        tasa = Decimal(str(it.get("impuesto") or 0))
        base = precio * cant
        sub += base
        imp += (base * tasa / 100).quantize(Decimal("0.01"))
        lineas.append((str(it["descripcion"])[:250], base + (base * tasa / 100).quantize(Decimal("0.01")), int(cant), tasa))
    total = sub + imp
    with engine.begin() as c:
        fid = c.execute(text("INSERT INTO facturas (legal, idcliente, emitido, vencimiento, pago, total, forma, estado, tipo, cobrado, iva_igv, "
                             "sub_total, impuesto, saldo, moneda, otros_impuestos) VALUES (0, :c, :e, :v, '0000-00-00', :t, '', 'No pagado', 1, 0, "
                             ":i, :s, :im, 0, 1, '0;0;0')"),
                        {"c": cid, "e": emit, "v": venc, "t": total, "i": imp, "s": sub, "im": "SI" if imp else "NO"}).lastrowid
        for de, m, u, tasa in lineas:
            c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, impuesto911, "
                           "clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :m, 0, :u, :t, 0, 0, '', 0, 0)"),
                      {"f": fid, "d": de, "m": m, "u": u, "t": tasa})
    crud.log(cid, op, f"Factura libre creada vía API - Factura ID: {fid}")
    return _r(mensaje="Factura libre creada correctamente", subtotal=_soles(sub), impuesto=_soles(imp), total=_soles(total),
              factura_id=int(fid), factura_pdf=f"/facturas/{int(fid)}/pdf")


def _aplicar_config(cid: int, cfg: dict, imp: dict | None = None):
    cols = {"tipopago", "diapago", "diafactura", "impuesto", "corteautomatico", "meses", "mora", "reconexion", "tipoaviso",
            "avisopantalla", "tiporecordatorio", "avisosms", "avisosms2", "avisosms3", "limit_velocidad", "fecha_factura", "fecha_corte_fija"}
    datos = {k: v for k, v in cfg.items() if k in cols}
    if imp:
        datos["otros_impuestos"] = ";".join(str(imp.get(str(i), imp.get(i, 0)) or 0) for i in (1, 2, 3))
    if datos:
        crud.guardar("tblavisouser", "cliente", cid, datos)


def change_facturacion_config(d, op):
    from . import phpser
    cid = int(d["id_cliente"])
    if not valor("SELECT COUNT(*) FROM tblavisouser WHERE cliente=:i", i=cid):
        return _e("Cliente no encontrado")
    if d.get("id_plantilla"):
        p = fila("SELECT data FROM predeterminado WHERE id=:i", i=int(d["id_plantilla"]))
        if not p:
            return _e("Plantilla no encontrada")
        x = phpser.loads(p["data"] or "") or {}
        _aplicar_config(cid, x.get("config") or {}, x.get("impuestos") or {})
        crud.log(cid, op, f"Configuración de facturación aplicada vía API con la plantilla {int(d['id_plantilla'])}")
        return _r(mensaje="Cambios en configuración y facturación aplicado mediante plantilla correctamente")
    m = {"tipo_facturacion": "tipopago", "dia_pago": "diapago", "crear_factura": "diafactura", "dias_de_gracia": "corteautomatico",
         "aplicar_corte": "meses", "aviso_nueva_factura": "tipoaviso", "aviso_en_pantalla": "avisopantalla",
         "recordatorio_de_pago": "tiporecordatorio", "recordatorio_1": "avisosms", "recordatorio_2": "avisosms2", "recordatorio_3": "avisosms3",
         "fecha_fija": "fecha_factura", "corte_programado": "fecha_corte_fija"}
    cfg = {col: str(d[k]) for k, col in m.items() if k in d and d[k] is not None}
    if "dia_pago" in d and not 1 <= int(d["dia_pago"]) <= 28:
        return _e("dia_pago debe estar entre 1 y 28")
    if "crear_factura" in d and int(d["crear_factura"]) > 25:
        return _e("crear_factura: máximo 25 días antes")
    if "dias_de_gracia" in d and int(d["dias_de_gracia"]) > 25:
        return _e("dias_de_gracia: máximo 25 días")
    if "aplicar_corte" in d and int(d["aplicar_corte"]) > 12:
        return _e("aplicar_corte: máximo 12 meses")
    if "tipo_impuesto" in d:
        cfg["impuesto"] = {0: "NADA", 1: "NO", 2: "SI"}.get(int(d["tipo_impuesto"]), "NO")
    for k, col in (("aplicar_mora", "mora"), ("aplicar_reconexion", "reconexion")):
        if k in d:
            cfg[col] = "on" if str(d[k]).lower() in ("1", "true", "on") else ""
    if "bajar_velocidad" in d:
        cfg["limit_velocidad"] = "1" if str(d["bajar_velocidad"]).lower() in ("1", "true", "on") else "0"
    imp = {str(i): d[f"impuesto{i}"] for i in (1, 2, 3) if f"impuesto{i}" in d} or None
    if imp:
        actual = (valor("SELECT otros_impuestos FROM tblavisouser WHERE cliente=:i", i=cid) or "0;0;0").split(";") + ["0", "0", "0"]
        imp = {str(i): imp.get(str(i), actual[i - 1]) for i in (1, 2, 3)}
    _aplicar_config(cid, cfg, imp)
    from . import cargos
    cargos.limpiar_cache()
    crud.log(cid, op, "Configuración de facturación modificada vía API")
    return _r(mensaje="Cambios en configuración y facturación aplicado correctamente")


def get_plantillas_facturacion(d, op):
    from . import phpser
    cond, p = ["1=1"], {}
    if d.get("id"):
        cond.append("id=:i"); p["i"] = int(d["id"])
    if d.get("nombre"):
        cond.append("nombre LIKE :n"); p["n"] = f"%{d['nombre']}%"
    out = []
    for x in filas(f"SELECT id, nombre, data FROM predeterminado WHERE {' AND '.join(cond)} ORDER BY id", **p):
        out.append({"id": int(x["id"]), "nombre": x["nombre"], "datos": phpser.loads(x["data"] or "") or {}})
    return _r(mensaje="Plantillas obtenidas correctamente.", plantillas=out)


def base_facturas(d, op):
    est = {"0": "pagado", "1": "No pagado", "2": "anulado"}
    campo = "vencimiento" if d.get("tipo_fecha") == "vencimiento" else "emitido"
    cond, p = [f"f.{campo} BETWEEN :a AND :b"], {"a": d["fecha_inicio"], "b": d["fecha_fin"]}
    if str(d.get("estado", "")) in est:
        cond.append("f.estado=:e"); p["e"] = est[str(d["estado"])]
    lista = filas(f"SELECT f.*, u.correo, u.movil, u.cedula, u.nombre nombre_cliente FROM facturas f LEFT JOIN usuarios u ON u.id=f.idcliente "
                  f"WHERE {' AND '.join(cond)} ORDER BY f.id DESC LIMIT :l", l=_lim(d), **p)
    from fastapi.responses import JSONResponse
    return JSONResponse({"estado": "exito", "facturas": [{**{k: _s(v) for k, v in x.items()}, "url_pdf": f"/facturas/{int(x['id'])}/pdf"}
                                                          for x in lista]})


def get_payment_link(d, op):
    if not str(d.get("pasarela") or "").strip():
        return _e("Falta el parámetro «pasarela» (por ejemplo MercadoPago)")
    return _e(f"La pasarela {d.get('pasarela')} no está configurada en Inventa ISP")


# ---------------------------------------------------------------- planes y promociones (solo lectura, para el bot de WhatsApp)
def get_planes(d, op):
    """Planes a la venta (habilitados y con precio; sin cortesías): nombre, descripción, velocidad y precio. Sin datos de red."""
    cond, p = ["is_disabled=0", "costo>0"], {}   # sin planes de cortesía (S/ 0)
    if d.get("id"):
        cond.append("id=:i"); p["i"] = int(d["id"])
    if d.get("plan"):
        cond.append("(plan LIKE :n OR descripcion LIKE :n)"); p["n"] = f"%{d['plan']}%"
    out = [{"id": int(x["id"]), "plan": x["plan"], "descripcion": x["descripcion"] or "", "velocidad": x["velocidad"] or "",
            "costo": _s(Decimal(x["costo"] or 0).quantize(Decimal("0.01"))), "costo2": _soles(x["costo"])}
           for x in filas(f"SELECT id, plan, descripcion, velocidad, costo FROM perfiles WHERE {' AND '.join(cond)} ORDER BY costo, plan "
                          "LIMIT :l", l=_lim(d, 500), **p)]
    return _r(mensaje="Consulta realizada correctamente.", planes=out)


def get_promociones(d, op):
    """Promociones activas y vigentes hoy (Servicios › Promociones), con su condición en texto y el plan al que aplican."""
    from . import promociones
    planes = {int(x["id"]): x for x in filas("SELECT id, plan, costo FROM perfiles")}
    out = []
    for x in promociones.activas(int(d.get("idperfil") or 0)):
        pl = planes.get(int(x["idperfil"] or 0))
        out.append({"id": int(x["id"]), "nombre": x["nombre"], "descripcion": x["descripcion"] or "", "tipo": x["tipo"],
                    "valor": _s(x["valor"]), "meses": int(x["meses"] or 0), "permanencia_meses": int(x["permanencia"] or 0),
                    "condicion": promociones.texto_condicion(x), "vigente_hasta": _s(x["vigente_hasta"]) or "",
                    "idperfil": int(x["idperfil"] or 0), "plan": pl["plan"] if pl else "Todos los planes",
                    "costo_plan": _s(pl["costo"]) if pl else ""})
    return _r(mensaje="Consulta realizada correctamente.", promociones=out)


# ---------------------------------------------------------------- clientes
def get_all_clients(d, op):
    est = {"0": "ACTIVO", "1": "SUSPENDIDO", "2": "RETIRADO"}
    cond, p = ["1=1"], {}
    if str(d.get("estado", "")) in est:
        cond.append("u.estado=:e"); p["e"] = est[str(d["estado"])]
    lim = _lim(d)
    pag = max(int(d.get("pagina") or 1), 1)
    lista = filas(f"SELECT u.id, u.nombre, u.estado, u.correo, u.telefono, u.movil, u.cedula, u.pasarela, u.codigo, u.direccion_principal, "
                  f"(SELECT COUNT(*) FROM tblservicios s WHERE s.idcliente=u.id) servicios FROM usuarios u WHERE {' AND '.join(cond)} "
                  f"ORDER BY u.id LIMIT :l OFFSET :o", l=lim, o=(pag - 1) * lim, **p)
    from fastapi.responses import JSONResponse
    return JSONResponse({"estado": "exito", "clientes": [{**{k: _s(v) for k, v in x.items()}, "id": int(x["id"]),
                                                          "servicios": int(x["servicios"])} for x in lista]})


# ---------------------------------------------------------------- gestión personal
ESTADO_TAREA = {0: "Pendiente", 1: "Cerrado", 2: "En curso"}


def create_tarea(d, op):
    from . import phpser
    sub = d.get("tareas") or []
    if isinstance(sub, dict):
        sub = [sub]
    datos = {"titulo": d["titulo"], "fecha_inicio": d["fecha_inicio"], "horas": int(d.get("horas") or 1), "minutos": int(d.get("minutos") or 0),
             "direccion": d.get("direccion", ""), "operador": int(d.get("operador") or 0), "cliente": str(d.get("cliente") or ""),
             "gps": d.get("gps", ""), "descripcion": d.get("descripcion", ""), "estado": int(d.get("estado") or 0),
             "tareas": phpser.dumps([{"estado": str(int(x.get("estado") or 0)), "tarea": str(x.get("tarea") or "")} for x in sub])}
    tid = crud.guardar("tareas", "id", 0, crud.completar("tareas", datos))
    return _r(code="000", mensaje="Tarea creada correctamente.", tarea_id=int(tid))


def get_tareas(d, op):
    from . import phpser
    cond, p = ["1=1"], {}
    if str(d.get("estado", "")) in ("0", "1", "2"):
        cond.append("estado=:e"); p["e"] = int(d["estado"])
    if d.get("idtarea"):
        cond.append("id=:i"); p["i"] = int(d["idtarea"])
    if d.get("cliente"):
        cond.append("cliente=:c"); p["c"] = str(d["cliente"])
    out = []
    for x in filas(f"SELECT * FROM tareas WHERE {' AND '.join(cond)} ORDER BY id DESC LIMIT :l", l=_lim(d), **p):
        sub = phpser.loads(x.get("tareas") or "") or []
        sub = list(sub.values()) if isinstance(sub, dict) else sub
        out.append({"id": int(x["id"]), "titulo": x["titulo"], "estado": ESTADO_TAREA.get(int(x["estado"] or 0), str(x["estado"])),
                    "fecha_inicio": _s(x["fecha_inicio"]), "horas": int(x["horas"] or 0), "cliente": int(x["cliente"] or 0) if str(x["cliente"] or "").isdigit() else x["cliente"],
                    "operador": int(x["operador"] or 0), "minutos": int(x["minutos"] or 0), "direccion": x["direccion"] or "", "gps": x["gps"] or "",
                    "descripcion": x["descripcion"] or "", "departamento": int(x["departamento"] or 0),
                    "lista_tareas": [{"estado": "Completado" if str(t.get("estado")) == "1" else "Pendiente", "tarea": t.get("tarea", "")} for t in sub]})
    return _r(mensaje="Operación exitosa", tareas=out)


def get_operadores(d, op):
    roles = {0: "Administrador", 1: "Pagos", 2: "Soporte Técnico", 3: "Vendedor"}
    cond, p = ["1=1"], {}
    for k, col in (("id", "id"), ("rol", "privilege"), ("estado", "estado")):
        if str(d.get(k, "")) != "":
            cond.append(f"{col}=:{k}"); p[k] = int(d[k])
    for k in ("correo", "username"):
        if d.get(k):
            cond.append(f"{k}=:{k}"); p[k] = d[k]
    lista = filas(f"SELECT id, username, nombre, correo, estado, movil, privilege FROM login WHERE {' AND '.join(cond)} ORDER BY id LIMIT :l",
                  l=_lim(d), **p)
    return _r(mensaje="Operación exitosa", operadores=[{"id": int(x["id"]), "username": x["username"], "nombre": x["nombre"], "correo": x["correo"],
                                                        "estado": "Habilitado" if int(x["estado"] or 0) == 1 else "Deshabilitado",
                                                        "movil": x["movil"] or "", "rol": roles.get(int(x["privilege"] or 0), "")} for x in lista])


def get_departamentos(d, op):
    cond, p = ["1=1"], {}
    if d.get("id"):
        cond.append("id=:i"); p["i"] = int(d["id"])
    if d.get("portal") == "on":
        cond.append("portal='on'")
    if d.get("departamento"):
        cond.append("dp LIKE :dp"); p["dp"] = f"%{d['departamento']}%"
    lista = filas(f"SELECT * FROM departamentos WHERE {' AND '.join(cond)} ORDER BY id LIMIT :l", l=_lim(d), **p)
    return _r(mensaje="Operación exitosa", departamentos=[{"id": int(x["id"]), "dp": x["dp"], "dsp": x["dsp"], "maildp": x["maildp"], "color": x["color"],
                                                          "portal": "Visible" if x["portal"] == "on" else "No visible",
                                                          "asuntos": [a.strip() for a in (x["asuntos"] or "").replace("\\n", "\n").split("\n") if a.strip()]}
                                                         for x in lista])


# ---------------------------------------------------------------- servicios
def _servicio_datos(d) -> dict:
    s = {"nodo": int(d["id_router"]), "idperfil": int(d["id_perfil"]), "redipv4": int(d["id_red_ipv4"])}
    red = fila("SELECT tipo FROM ipv4 WHERE id=:i", i=s["redipv4"])
    if not red:
        raise ValueError("id_red_ipv4 no existe")
    s["tipoipv4"] = str(red["tipo"])
    if d.get("ipv4"):
        s["ip"] = ",".join(d["ipv4"]) if isinstance(d["ipv4"], list) else str(d["ipv4"])
    for k, col in (("mac", "mac"), ("userppp", "pppuser"), ("passppp", "ppppass"), ("direccion", "direccion"), ("coordenadas", "coordenadas"),
                   ("costo", "costo"), ("description_perfil", "descripcion"), ("ipv6_duid", "ipv6_duid"), ("ipv6", "ipv6")):
        if d.get(k) not in (None, ""):
            s[col] = str(d[k])
    if d.get("fecha_instalación") or d.get("fecha_instalacion"):
        s["instalado"] = str(d.get("fecha_instalación") or d.get("fecha_instalacion"))[:10]
    if "excluir_firewall" in d:
        s["firewall_state"] = "1" if str(d["excluir_firewall"]).lower() in ("1", "true") else "0"
    if isinstance(d.get("caja_nap"), dict):
        s["idnap"], s["portnap"] = int(d["caja_nap"].get("id_caja") or 0), int(d["caja_nap"].get("puerto") or 0)
    if isinstance(d.get("equipo_receptor"), dict):
        e = d["equipo_receptor"]
        s["emisor"] = int(e.get("id") or 0)
        if e.get("ip"):
            s["ipap"] = e["ip"]
        for k, col in (("tipo", "antena"), ("comunidad", "snmp_comunidad"), ("usuario", "user_ubnt"), ("password", "pass_ubnt")):
            if e.get(k) not in (None, ""):
                s[col] = str(e[k])
    plan = fila("SELECT plan, costo FROM perfiles WHERE id=:i", i=s["idperfil"])
    if not plan:
        raise ValueError("id_perfil no existe")
    if not valor("SELECT COUNT(*) FROM server WHERE id=:i", i=s["nodo"]):
        raise ValueError("id_router no existe")
    s.setdefault("costo", str(plan["costo"]))
    s.setdefault("descripcion", plan["plan"])
    if s.get("mac") and valor("SELECT COUNT(*) FROM tblservicios WHERE mac=:m AND mac<>''", m=s["mac"]):
        raise ValueError("La MAC ya está registrada en otro servicio")
    return s


def new_service(d, op):
    from . import promociones, provision
    cid = int(d["id_cliente"])
    if not valor("SELECT COUNT(*) FROM usuarios WHERE id=:i", i=cid):
        return _e("Cliente no encontrado")
    try:
        s = _servicio_datos(d)
    except ValueError as e:
        return _e(str(e))
    if s.get("pppuser") and valor("SELECT COUNT(*) FROM tblservicios WHERE pppuser=:u", u=s["pppuser"]):
        return _e("Ese usuario PPP ya existe")
    sid = int(crud.guardar("tblservicios", "id", 0, crud.completar("tblservicios", {**s, "idcliente": cid, "tiposervicio": "internet",
                                                                                     "status_user": "OFFLINE"})))
    mk = provision.seguro(provision.alta, sid)
    ini = str(s.get("instalado") or "")
    promociones.al_guardar_servicio(sid, cid, int(s["idperfil"]), date.fromisoformat(ini[:10]) if ini > "1900" else date.today(), op)
    crud.log(cid, op, f"Nuevo servicio agregado vía API - ID {sid}" + (f" | {mk}" if mk else ""))
    return _r(servicio_id=sid, mensaje="Servicio registrado correctamente.")


def edit_service(d, op):
    from . import provision
    sid = int(d["id_servicio"])
    antes = fila("SELECT * FROM tblservicios WHERE id=:i", i=sid)
    if not antes:
        return _e("Servicio no encontrado")
    try:
        s = _servicio_datos(d)
    except ValueError as e:
        return _e(str(e))
    if s.get("pppuser") and valor("SELECT COUNT(*) FROM tblservicios WHERE pppuser=:u AND id<>:i", u=s["pppuser"], i=sid):
        return _e("Ese usuario PPP ya existe")
    crud.guardar("tblservicios", "id", sid, s)
    mk = provision.seguro(provision.actualizar, sid, antes)
    crud.log(int(antes["idcliente"]), op, f"Servicio editado vía API - ID {sid}" + (f" | {mk}" if mk else ""))
    return _r(servicio_id=sid, mensaje="Servicio editado correctamente.")


def get_cajas_nap(d, op):
    cond, p = ["1=1"], {}
    if d.get("id"):
        cond.append("id=:i"); p["i"] = int(d["id"])
    for k in ("descripcion", "ubicacion", "coordenadas"):
        if d.get(k):
            cond.append(f"{k} LIKE :{k}"); p[k] = f"%{d[k]}%"
    if d.get("puertos"):
        cond.append("puertos=:pu"); p["pu"] = int(d["puertos"])
    out = []
    for x in filas(f"SELECT * FROM nap WHERE {' AND '.join(cond)} ORDER BY id LIMIT :l", l=_lim(d), **p):
        usados = int(valor("SELECT COUNT(*) FROM tblservicios WHERE idnap=:i", i=x["id"]) or 0)
        out.append({**{k: _s(v) for k, v in x.items()}, "resumen_puertos": {"total": int(x["puertos"] or 0), "usados": usados,
                                                                            "libres": max(int(x["puertos"] or 0) - usados, 0)}})
    return _r(mensaje="Operación exitosa", datos=out)


def get_redes_ipv4(d, op):
    import ipaddress
    cond, p = ["1=1"], {}
    if d.get("id_router"):
        cond.append("nodo=:n"); p["n"] = int(d["id_router"])
    if str(d.get("tipo", "")) in ("0", "1"):
        cond.append("tipo=:t"); p["t"] = int(d["tipo"])
    n_libres = int(d.get("total_libres") or 5)
    usadas = {ip.strip() for x in filas("SELECT ip FROM tblservicios WHERE ip<>''") for ip in (x["ip"] or "").split(",")}
    out = []
    for x in filas(f"SELECT * FROM ipv4 WHERE {' AND '.join(cond)} ORDER BY id", **p):
        libres = {}
        if str(x["tipo"]) == "0":  # estática: primeras IP libres de cada rango /24
            for r in [r.strip() for r in (x["rangos"] or "").split(",") if r.strip()]:
                try:
                    hosts = list(ipaddress.ip_network(f"{r}/24", strict=False).hosts())[1:]
                except ValueError:
                    continue
                libres[r] = [str(h) for h in hosts if str(h) not in usadas][:n_libres]
        out.append({"id": int(x["id"]), "nodo": int(x["nodo"] or 0), "nombre": x["nombre"], "red": x["red"], "cidr": str(x["cidr"]),
                    "tipo": "ESTÁTICO" if str(x["tipo"]) == "0" else "POOL", "rangos": x["rangos"], "host": int(x["host"] or 0), "ips_libres": libres})
    return _r(mensaje="Operación exitosa", datos=out)


def _consultar(rid: int, ruta: str, filtro: str):
    """Solo lectura en el MikroTik (requiere el usuario API del router en Gestión de Red › Routers)."""
    from . import mikrotik
    api = mikrotik.conectar(rid)
    try:
        return api.leer(ruta, filtro)
    finally:
        api.cerrar()


def get_mac_from_ip(d, op):
    try:
        r = _consultar(int(d["id_router"]), "/ip/arp/print", f"?address={d['ip_address']}")
    except Exception as e:  # noqa: BLE001
        return _e(f"No se pudo consultar el router: {e}")
    mac = (r[0].get("mac-address") if r else "") or ""
    return _r(mac_address=mac, mensaje="Consulta realizada correctamente." if mac else "No se encontró la IP en el router.")


def get_ipv6_from_duid(d, op):
    try:
        r = _consultar(int(d["id_router"]), "/ipv6/dhcp-server/binding/print", f"?duid={d['duid']}")
    except Exception as e:  # noqa: BLE001
        return _e(f"No se pudo consultar el router: {e}")
    ip = (r[0].get("address") if r else "") or ""
    return _r(ipv6_address=ip, mensaje="Consulta realizada correctamente." if ip else "No se encontró el DUID en el router.")


# ---------------------------------------------------------------- SmartOLT (InventaOLT)
def _olt(ruta):
    from . import olt
    return olt._get(ruta)


def smartolt_authorize_onu(d, op):
    """En MikroWISP autoriza la ONU en SmartOLT. Aquí la ONU ya se autoriza en InventaOLT: se registra en el servicio del
    cliente (serie, modo CATV y datos de la ONU), igual que la ventana «ONU CLIENTE»."""
    from . import olt
    sid = int(d["id_servicio"])
    modo = "INTERNET + CATV" if str(d.get("modo_operacion", "1")) == "1" else "INTERNET"
    try:
        r = olt.registrar(str(d["sn"]), sid, modo, op, "api")
    except ValueError as e:
        return _e(str(e))
    info = {k: d.get(k) for k in ("vlan_id", "profile_up", "profile_down", "onu_type_id", "onu_type_name", "onu_mode", "use_custom_profile",
                                  "zone", "odb", "dns1", "dns2") if d.get(k) not in (None, "")}
    with engine.begin() as c:
        c.execute(text("UPDATE tblservicios SET smartolt=:j, smartolt_catv=:m WHERE id=:i"),
                  {"j": json.dumps(info, ensure_ascii=False), "m": 1 if modo != "INTERNET" else 0, "i": r["servicio_id"]})
    return _r(mensaje="Onu autorizado correctamente")


def _cat(tipo):
    from . import olt_cat
    return olt_cat.lista(tipo)


def smartolt_get_vlans(d, op):
    out = [{"id": int(x["id"]), "descripcion": x["nombre"], "id_olt": x["olt_id"], "olt_nombre": x["olt"], "id_vlan": x["vlan"]} for x in _cat("vlans")]
    if d.get("id_olt"):
        out = [x for x in out if str(x["id_olt"]) == str(d["id_olt"])]
    if d.get("id_vlan"):
        out = [x for x in out if str(x["id_vlan"]) == str(d["id_vlan"])]
    return _r(mensaje="Consulta realizada correctamente.", vlans=out)


def smartolt_get_zonas(d, op):
    out = [{"id": int(x["id"]), "nombre_zona": x["nombre"]} for x in _cat("zonas")]
    if d.get("nombre_zona"):
        out = [x for x in out if str(d["nombre_zona"]).lower() in str(x["nombre_zona"]).lower()]
    return _r(mensaje="Consulta realizada correctamente.", zonas=out)


def smartolt_get_profiles(d, op):
    out = [{"id": int(x["id"]), "nombre_profile": x["nombre"], "tipo_profile": x["sentido"]} for x in _cat("perfiles")]
    if d.get("tipo_profile") in ("UP", "DOWN"):
        out = [x for x in out if x["tipo_profile"] == d["tipo_profile"]]
    return _r(mensaje="Consulta realizada correctamente.", profiles=out)


def smartolt_get_odb(d, op):
    out = [{"id": int(x["id"]), "nombre_odb": x["nombre"]} for x in _cat("odb")]
    if d.get("nombre_odb"):
        out = [x for x in out if str(d["nombre_odb"]).lower() in str(x["nombre_odb"]).lower()]
    return _r(mensaje="Consulta realizada correctamente.", odbs=out)


METODOS = {
    "CreateInvoiceLibre": create_invoice_libre, "ChangeFacturacionConfig": change_facturacion_config,
    "GetPlantillasFacturacion": get_plantillas_facturacion, "BaseFacturas": base_facturas, "GetPaymentLink": get_payment_link,
    "GetAllClients": get_all_clients, "CreateTarea": create_tarea, "GetTareas": get_tareas, "GetOperadores": get_operadores,
    "GetDepartamentos": get_departamentos, "NewService": new_service, "EditService": edit_service, "GetCajasNap": get_cajas_nap,
    "GetRedesIpv4": get_redes_ipv4, "GetMacFromIp": get_mac_from_ip, "GetIpv6FromDuid": get_ipv6_from_duid,
    "SmartOltAuthorizeONU": smartolt_authorize_onu, "SmartOltGetVlans": smartolt_get_vlans, "SmartOltGetZonas": smartolt_get_zonas,
    "SmartOltGetProfiles": smartolt_get_profiles, "SmartOltGetODB": smartolt_get_odb,
    "GetPlanes": get_planes, "GetPromociones": get_promociones,
}
