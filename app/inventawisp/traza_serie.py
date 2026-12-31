"""Almacén › Buscar serie (Julio 29/12/2026): se escribe la serie, completa o solo el final, y se ve dónde está hoy y su traza:
conteo, ingresos y salidas del almacén, en qué cliente se puso, a qué equipo reemplazó o cuál la reemplazó y por qué, recojos y
estado en InventaOLT. Solo lee; no cambia nada. La ven solo Almacén y el administrador (permiso de editar productos de almacén).

- Una misma ONU puede estar escrita con otro prefijo: se junta por los últimos 8 caracteres, como en series_uso.
- El servicio, el vínculo y el almacén guardan solo el estado actual: el paso por clientes anteriores sale de las órdenes, las
  ventas instaladas y el registro de actividad.
- La fecha del Kardex es la de registro; la de instalación es la del trabajo.
"""
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Request

from . import series_uso
from .db import filas

r = APIRouter()
MIN = 4
MARCAS = {"recogido": "El técnico la recogió", "danado": "El técnico la recogió dañada", "no_entrego": "El cliente no la entregó"}


def _limpia(s) -> str:
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum() and ch.isascii())


def _k(s) -> str:
    return _limpia(s)[-8:]


def _onus() -> tuple[list[dict], str]:
    try:
        from . import olt
        return olt.datos()["onus"], ""
    except Exception as e:  # noqa: BLE001
        return [], str(e)[:150] or "sin respuesta"


def _fuentes() -> list[tuple[str, str]]:
    """(tabla, columna) donde puede estar escrita una serie."""
    f = [("tblservicios", "onu_sn"), ("iw_alm_series", "serie"), ("iw_alm_kardex", "serie"), ("iw_alm_conteo_items", "serie"), ("iw_onu_vinculo", "sn"),
         ("iw_erp_ordenes", "onu_nueva"), ("iw_erp_ordenes", "onu_vieja"), ("iw_recojo_items", "serie")]
    hay = {t: series_uso._hay(t) for t in {x[0] for x in f}}
    return [x for x in f if hay[x[0]]]


def buscar(q: str, onus: list[dict]) -> list[str]:
    """Series que terminan en lo escrito; si ninguna, las que lo contienen. Una por equipo, la escritura más larga."""
    q = _limpia(q)
    if len(q) < MIN:
        return []
    fuentes = _fuentes()
    for patron in (f"%{q}", f"%{q[-8:]}" if len(q) > 8 else "", f"%{q}%"):
        if not patron:
            continue
        halladas = set()
        for t, col in fuentes:
            halladas |= {_limpia(x["s"]) for x in filas(f"SELECT DISTINCT {col} s FROM {t} WHERE {col} LIKE :p LIMIT 60", p=patron)}
        nucleo = patron.strip("%")
        halladas |= {s for s in (_limpia(o.get("sn")) for o in onus) if (nucleo in s if patron.endswith("%") else s.endswith(nucleo))}
        por: dict[str, str] = {}
        for s in halladas - {""}:
            if len(s) > len(por.get(_k(s), "")):
                por[_k(s)] = s
        if por:
            return sorted(por.values())[:40]
    # un equipo que se cambió durante la instalación puede haber quedado solo en el registro de actividad
    # (la palabra debe ser más larga que lo escrito: un DNI de 8 cifras no es una serie)
    if len(q) >= 8 and any(len(m) > 8 for _t in filas("SELECT log FROM logsistema WHERE log LIKE :p LIMIT 20", p=f"%{q[-8:]}%")
                           for m in re.findall(rf"\b(\w*{q[-8:]})\b", _t["log"], re.I)):
        return [q]
    return []


def _fecha(v) -> datetime | None:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(v or "").replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None


def _sin_datos(t: str) -> str:
    """El registro del cliente lleva su usuario PPPoE y su WiFi: aquí no hacen falta."""
    t = re.sub(r"\s*·\s*WiFi anotado:.*$", "", str(t or ""), flags=re.S)
    return re.sub(r"[,.]?\s*PPPoE \S+@\S+( a configurar en la ONU nueva \(la OLT no lo tenía\))?", "", t).strip()


def _cierre(t: str, k: str) -> str:
    """Nota de cierre sin datos de acceso ni la señal de otra ONU."""
    partes = [x for x in re.split(r"\s*·\s*", _sin_datos(t)) if x]
    return " · ".join(x for x in partes if not (re.match(r"ONU \S+:", x) and k not in _k(x.split(":")[0])))


def traza(serie: str, onus: list[dict], error_olt: str = "") -> dict:
    from . import ordenes, trabajos_alm
    k = _k(serie)
    like = f"%{k}"
    hay = {t for t, _ in _fuentes()}
    quien = {int(x["id"]): x["nombre"] or "" for x in filas("SELECT id, nombre FROM login")}
    alms = {int(x["id"]): x["nombre"] for x in filas("SELECT id, nombre FROM iw_almacenes")} if series_uso._hay("iw_almacenes") else {}
    ev: list[dict] = []

    def suceso(fecha, clase, titulo, **d):
        f = _fecha(fecha)
        if f:
            ev.append({"fecha": f, "clase": clase, "titulo": titulo, "por": "", "cliente_id": 0, "lineas": [], "url": "", "enlace": "", "anulado": False, **d})

    # ---- conteo
    if "iw_alm_conteo_items" in hay:
        for x in filas("SELECT i.creado, i.op, i.ubicacion, i.nota, i.conteo_id, c.nombre, c.almacen_id FROM iw_alm_conteo_items i "
                       "JOIN iw_alm_conteos c ON c.id=i.conteo_id WHERE i.serie LIKE :s", s=like):
            suceso(x["creado"], "conteo", f"Contada en {alms.get(int(x['almacen_id']), 'el almacén')}", por=quien.get(int(x["op"] or 0), ""),
                   lineas=[z for z in (x["nombre"], x["ubicacion"] and f"Ubicación: {x['ubicacion']}", x["nota"]) if z],
                   url=f"/almacen/conteos/{x['conteo_id']}", enlace="Ver conteo")

    # ---- almacén: un suceso por vale
    alm = None
    if "iw_alm_series" in hay:
        a = filas("SELECT s.*, p.producto FROM iw_alm_series s LEFT JOIN productos p ON p.id=s.producto_id WHERE s.serie LIKE :s ORDER BY s.serie=:e DESC LIMIT 1",
                  s=like, e=serie)
        alm = a[0] if a else None
    if "iw_alm_kardex" in hay:
        from . import kardex
        vales: dict[int, dict] = {}
        for x in filas("SELECT x.*, m.numero, m.tipo mtipo, m.estado, m.motivo, m.referencia, m.origen_id, m.destino_id, m.ref_tipo, m.cliente_id mcli, "
                       "m.anulado, m.anulado_por, m.anulado_motivo FROM iw_alm_kardex x LEFT JOIN iw_alm_movs m ON m.id=x.mov_id "
                       "WHERE x.serie LIKE :s AND x.tipo<>'anulacion' ORDER BY x.id", s=like):
            v = vales.setdefault(int(x["mov_id"] or 0) or -int(x["id"]), {**x, "ya": ""})
            if x["mtipo"] == "inicial" and x["tipo"] == "salida":
                v["ya"] = str(x["detalle"] or "")
        for x in vales.values():
            t = x["mtipo"] or x["tipo"]
            de, a_ = alms.get(int(x["origen_id"] or 0), ""), alms.get(int(x["destino_id"] or 0), "")
            tit = {"inicial": f"Entró al stock de {a_}", "ingreso": f"Ingresó a {a_}", "entrega": f"Se entregó a {a_}", "devolucion": f"Se devolvió a {a_}",
                   "traslado": f"Pasó de {de} a {a_}", "salida": f"Salió de {de}", "baja": f"Dada de baja en {de}"}.get(t) or kardex.TIPOS.get(t, ("", t))[1]
            anul = x["estado"] == "anulado"
            det = (x["ya"] or str(x["detalle"] or x["referencia"] or "")).replace("Conteo Conteo ", "Conteo ")
            suceso(x["fecha"], "almacen", tit, por=quien.get(int(x["op"] or 0), ""), cliente_id=int(x["mcli"] or 0), anulado=anul, tipo=t,
                   lineas=[z for z in (det, anul and f"Anulado por {quien.get(int(x['anulado_por'] or 0), '—')}: {x['anulado_motivo']}",
                                       x["estado"] == "por_recibir" and "Falta que quien la recibe confirme") if z],
                   url=f"/almacen/kardex/mov/{x['mov_id']}" if x["mov_id"] else "", enlace=x["numero"] or "")

    # ---- cambios de equipo
    clientes: set[int] = set()
    cambios = []
    if "iw_erp_ordenes" in hay:
        cambios = filas("SELECT o.*, p.nombre ntec FROM iw_erp_ordenes o LEFT JOIN iw_crm_personal p ON p.id=o.tecnico_id "
                        "WHERE o.reemplazado IS NOT NULL AND (o.onu_nueva LIKE :s OR o.onu_vieja LIKE :s) ORDER BY o.reemplazado", s=like)
    for o in cambios:
        cid = int(o["cliente_id"] or 0)
        clientes.add(cid)
        entra = _k(o["onu_nueva"]) == k
        otra = _limpia(o["onu_vieja"] if entra else o["onu_nueva"])
        mot = ordenes.MOTIVOS_CAMBIO.get(o["cambio_motivo"] or "", "")
        if not mot:  # cambio hecho sin pedir aprobación: el motivo quedó en el detalle
            m = re.search(r"Motivo: ([^.\n]+)", str(o["detalle"] or ""))
            mot = m.group(1).strip() if m else ""
        ok = quien.get(int(o["cambio_resolvio"] or 0), "")
        suceso(o["reemplazado"], "instalada" if entra else "retirada", "Se instaló por cambio de equipo" if entra else "Se retiró por cambio de equipo",
               por=o["ntec"] or "", cliente_id=cid, nombre=o["nombre"], otra=otra, otra_txt="Reemplazó a" if entra else "La reemplazó",
               lineas=[z for z in (mot and f"Motivo: {mot}", o["cambio_nota"] and f"Nota: {o['cambio_nota']}", ok and f"Aprobó: {ok}",
                                   o["nota_cierre"] and f"Cierre: {_cierre(o['nota_cierre'], k)}") if z],
               url=f"/almacen/trabajos?ver=orden-{o['id']}", enlace=f"Orden Nº {o['id']}")

    # ---- dónde está anotada hoy
    servicios = filas("SELECT s.id, s.idcliente, s.onu_sn, u.nombre, u.estado FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente WHERE s.onu_sn LIKE :s", s=like)
    clientes |= {int(s["idcliente"]) for s in servicios} | {e["cliente_id"] for e in ev if e["cliente_id"]}
    en_olt = [o for o in onus if _k(o.get("sn")) == k]
    clientes |= {int(o.get("idcliente") or 0) for o in en_olt}

    # ---- registro de actividad (el texto no tiene índice: cerca de 1 s, solo al buscar)
    cerca = [e["fecha"] for e in ev if e["clase"] in ("instalada", "retirada")]
    lineas = filas("SELECT log, fechalog, operador, idcliente FROM logsistema WHERE log LIKE :s ORDER BY id DESC LIMIT 200", s=f"%{k}%")
    aut = [_fecha(x["fechalog"]) for x in lineas if " autorizada en InventaOLT" in x["log"]]
    for x in lineas:
        t, f, cid = str(x["log"]), _fecha(x["fechalog"]), int(x["idcliente"] or 0)
        clientes.add(cid)
        if not f or re.match(r"Orden Nº \d+: Equipo reemplazado", t) or "ONU reemplazada" in t:
            if "ONU reemplazada" not in t:
                continue  # ya está como cambio de equipo
        d = {"por": quien.get(int(x["operador"] or 0), ""), "cliente_id": cid}
        m = re.search(r"(?:ONU reemplazada[^:]*): (\S+) .*?-> (\S+) .*?Motivo: ([^.]+)", t)
        if m:  # reemplazo hecho durante la instalación: queda solo en la venta y en este registro
            entra = _k(m.group(2)) == k
            suceso(f, "instalada" if entra else "retirada", "Se instaló por cambio de equipo" if entra else "Se retiró por cambio de equipo", **d,
                   otra=_limpia(m.group(1) if entra else m.group(2)), otra_txt="Reemplazó a" if entra else "La reemplazó",
                   lineas=[f"Motivo: {m.group(3).strip()}", *(n[:1] if (n := re.findall(r"Venta ERP Nº \d+", t)) else [])])
            continue
        if re.search(r"asociada al servicio", t) and any(abs(f - z) <= timedelta(minutes=2) for z in cerca + aut):
            continue
        if re.match(r"Orden de trabajo Nº \d+ cerrada", t):  # el cierre ya sale con el cambio de equipo
            n = re.search(r"Nº (\d+)", t).group(1)
            if any(int(o["id"]) == int(n) for o in cambios):
                continue
        m = re.search(r"autorizada en InventaOLT \(([^,)]+)", t)
        suceso(f, "red" if "InventaOLT" in t or "asociada" in t else "otro", f"Se autorizó en {m.group(1)}" if m else "Registro del cliente", **d,
               lineas=[] if m else [_sin_datos(t)[:300]])

    # autorizada desde InventaOLT; si entró por un reemplazo, esa fecha puede ser la del equipo anterior y no se muestra
    if not aut and not any(e["clase"] == "instalada" for e in ev):
        for o in en_olt:
            suceso(o.get("fecha_aut"), "red", f"Se autorizó en {o.get('olt') or ''} {o.get('puerto') or ''}:{o.get('onu_id') or ''}", cliente_id=int(o.get("idcliente") or 0))

    # ---- instalaciones (ventas): la ONU de hoy del servicio, o la que tenía antes de los cambios
    clientes.discard(0)
    if clientes and series_uso._hay("iw_erp_ventas"):
        ventas = [dict(v) for v in filas("SELECT v.*, l.nombre ntec FROM iw_erp_ventas v LEFT JOIN login l ON l.id=v.tecnico_id "
                                         f"WHERE v.estado='instalada' AND v.instalado IS NOT NULL AND v.cliente_id IN ({','.join(map(str, sorted(clientes)))})")]
        try:
            series = trabajos_alm.series_instaladas(ventas)
        except Exception:  # noqa: BLE001
            series = {}
        for v in ventas:
            if _k(series.get(int(v["id"]), "")) == k:
                suceso(v["instalado"], "instalada", "Se instaló en un servicio nuevo", por=v["ntec"] or "", cliente_id=int(v["cliente_id"]), nombre=v["nombre"],
                       url=f"/almacen/trabajos?ver=venta-{v['id']}", enlace=f"Instalación Nº {v['id']}")

    # ---- recojos
    if "iw_recojo_items" in hay:
        for x in filas("SELECT i.*, o.nombre, p.nombre ntec FROM iw_recojo_items i LEFT JOIN iw_erp_ordenes o ON o.id=i.orden_id "
                       "LEFT JOIN iw_crm_personal p ON p.id=o.tecnico_id WHERE i.serie LIKE :s", s=like):
            cid = int(x["cliente_id"] or 0)
            suceso(x["marcado"], "retirada" if x["estado"] in ("recogido", "danado") else "otro", MARCAS.get(x["estado"], "Recojo"), por=x["ntec"] or "",
                   cliente_id=cid, nombre=x["nombre"], recojo=True, lineas=[z for z in (x["nota"], f"Recojo, orden Nº {x['orden_id']}") if z])
            suceso(x["validado"], "almacen", "El almacén revisó el recojo", por=quien.get(int(x["validado_por"] or 0), ""), cliente_id=cid)

    nombres = {int(x["id"]): x for x in filas(f"SELECT id, nombre, estado FROM usuarios WHERE id IN ({','.join(map(str, sorted(clientes)))})")} if clientes else {}
    for e in ev:
        u = nombres.get(e["cliente_id"])
        e["nombre"] = (u["nombre"] if u else "") or e.get("nombre") or ""
    ev.sort(key=lambda e: e["fecha"])
    # vales anotados después de instalarla (regularización): no volvió al stock, se registró tarde
    puesta = False
    for e in ev:
        if e["anulado"]:
            continue
        if e["clase"] in ("instalada", "retirada"):
            puesta = e["clase"] == "instalada"
        elif e["clase"] == "almacen" and puesta and e.get("enlace", "")[:3] in ("INI", "ING", "SAL"):
            e["lineas"] = e["lineas"] + ["Se anotó en el almacén después de instalarse; no volvió al stock."]

    return {"serie": serie, "sucesos": ev, "error_olt": error_olt, "producto": (alm or {}).get("producto") or next((str(o.get("tipo") or "") for o in en_olt), ""),
            **_hoy(k, ev, alm, alms, servicios, en_olt, nombres)}


def _hoy(k, ev, alm, alms, servicios, en_olt, nombres) -> dict:
    """Dónde está hoy y lo que no cuadra."""
    def nom(cid):
        return (nombres.get(cid) or {}).get("nombre") or (f"cliente Nº {cid}" if cid else "")

    linea = next((o for o in en_olt if o.get("grupo") == "online"), None)
    o = linea or (en_olt[0] if en_olt else None)
    red = {"lugar": f"{o.get('olt') or ''} {o.get('puerto') or ''}:{o.get('onu_id') or ''}".strip(), "en_linea": o.get("grupo") == "online",
           "senal": o.get("dbm")} if o else None
    cid_olt = int((o or {}).get("idcliente") or 0)
    cid = cid_olt or (int(servicios[0]["idcliente"]) if servicios else 0)
    vivos = [e for e in ev if not e["anulado"]]
    pasos = [e for e in vivos if e["clase"] in ("instalada", "retirada")]
    en_alm = bool(alm and alm["estado"] == "almacen")
    d = {"estado": "", "tono": "gris", "donde": "", "cliente_id": 0, "red": red}
    activo = any(sv["estado"] == "ACTIVO" for sv in servicios)
    if linea or activo or ((servicios or cid_olt) and not en_alm):
        d.update(estado="Instalada" if linea or servicios else "Instalada, ONU apagada", tono="verde" if linea else "azul", cliente_id=cid, donde=nom(cid) or str((o or {}).get("nombre") or "Sin cliente vinculado"))
    elif en_alm:
        d.update(estado="En almacén", tono="azul", donde=alms.get(int(alm["almacen_id"]), "Sin almacén"))
    elif alm and alm["estado"] == "baja":
        d.update(estado="De baja", tono="rojo")
    elif pasos and pasos[-1]["clase"] == "retirada":
        d.update(estado="Retirada, sin ubicación registrada", tono="rojo", donde=f"La retiró {pasos[-1]['por']}" if pasos[-1]["por"] else "")
    elif alm:
        d.update(estado="Entregada a un cliente", tono="azul", cliente_id=int(alm["cliente_id"] or 0), donde=nom(int(alm["cliente_id"] or 0)))
    else:
        d.update(estado="Sin ubicación actual", tono="gris")

    avisos = []
    if en_alm and (linea or cid_olt or any(s["estado"] == "ACTIVO" for s in servicios)):
        avisos.append(f"Figura en stock en {alms.get(int(alm['almacen_id']), 'un almacén')} y a la vez instalada en un cliente: falta su salida del almacén.")
    if alm and alm["estado"] == "cliente" and cid and int(alm["cliente_id"] or 0) not in (0, cid):
        avisos.append(f"El almacén la tiene entregada a {nom(int(alm['cliente_id'])) or 'otro cliente'}, pero hoy está en {nom(cid)}.")
    if len({int(s["idcliente"]) for s in servicios}) > 1:
        avisos.append("Está anotada en los servicios de más de un cliente: " + ", ".join(sorted({s["nombre"] or "" for s in servicios})) + ".")
    if len(en_olt) > 1:
        avisos.append("Está autorizada en más de un lugar de InventaOLT: "
                      + ", ".join(f"{x.get('olt') or ''} {x.get('puerto')}:{x.get('onu_id')}" for x in en_olt) + ".")
    # retirada de un cliente y puesta en otro sin pasar por el almacén
    for a, b in zip(pasos, pasos[1:]):
        if a["clase"] == "retirada" and b["clase"] == "instalada" and a["cliente_id"] != b["cliente_id"]:
            entre = [e for e in vivos if a["fecha"] < e["fecha"] < b["fecha"] and e["clase"] in ("almacen", "conteo")]
            avisos.append(f"Se retiró de {a['nombre'] or 'un cliente'} el {a['fecha']:%d/%m/%Y} y se puso en {b['nombre'] or 'otro cliente'} el {b['fecha']:%d/%m/%Y}"
                          + ("." if entre else ", sin registro de que volviera al almacén ni de quién la tuvo entre esas fechas."))
    d["avisos"] = avisos
    return d


@r.get("/almacen/serie")
def pantalla(request: Request, q: str = "", s: str = ""):
    from . import acceso, inventario as inv, ordenes
    inv.tablas()
    ordenes.tablas()
    escrito = _limpia(s or q)[:40]
    halladas, t = [], None
    corta = bool(escrito) and len(escrito) < MIN
    if escrito and not corta:
        onus, err = _onus()
        halladas = buscar(escrito, onus)
        if s:  # elegida de la lista o desde un enlace: solo ese equipo
            halladas = [x for x in halladas if _k(x) == _k(escrito)] or halladas
        if len(halladas) == 1:
            t = traza(halladas[0], onus, err)
            abre = lambda u: bool(u) and acceso.puede(request.state.op, "GET", u.split("?")[0])  # noqa: E731
            for e in t["sucesos"]:
                e["url"] = e["url"] if abre(e["url"]) else ""
            t["abre_cliente"] = abre("/clientes/1")
    return inv._pagina(request, "alm_serie.html", titulo="Buscar serie", q=s or q, halladas=halladas, t=t, corta=corta, minimo=MIN)
