"""Facturación automática de Inventa ISP (reemplaza al cron de MikroWISP).

Todos los días, a la hora de Ajustes › Crontab:
- «Crear Facturas/Aplicar mora» (cron_factura): crea las facturas del ciclo (ciclo.facturas_a_crear: postpago, día de pago,
  días antes, prorrateo por días consumidos, mora y reconexión con los montos de la plantilla/cliente).
- «Aplicar corte» (cron_corte): suspende a los clientes con facturas vencidas fuera de los días de gracia (ciclo.cortes).

Modo (Ajustes › Facturación automática, iw_ajustes 'auto_modo'):
- apagado     : no hace nada.
- simulacion  : calcula y guarda lo que HARÍA (para comparar con MikroWISP), sin escribir facturas ni suspender.
- activo      : crea las facturas y suspende en la base. El corte en los MikroTik solo si además 'auto_corte_mikrotik' = on
                (y el router está autorizado en provision). Los avisos SMS/correo siguen el interruptor de envío real.

Cada tarea corre una sola vez por día (tabla iw_auto_ejecuciones, clave única fecha+tarea).
"""
import json
import threading
import time
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from .db import engine, fila, filas, valor

TAREAS = {"factura": ("cron_factura", "Crear facturas / aplicar mora"), "corte": ("cron_corte", "Aplicar corte")}
_LISTO = False


def tablas():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_auto_ejecuciones (id INT AUTO_INCREMENT PRIMARY KEY, fecha DATE NOT NULL, "
                       "tarea VARCHAR(20) NOT NULL, modo VARCHAR(12) NOT NULL, inicio DATETIME NOT NULL, fin DATETIME NULL, "
                       "cantidad INT NOT NULL DEFAULT 0, monto DECIMAL(12,2) NOT NULL DEFAULT 0, detalle MEDIUMTEXT, error TEXT, "
                       "por VARCHAR(60) NOT NULL DEFAULT 'automático', UNIQUE KEY u (fecha, tarea, modo))"))
    _LISTO = True


def ajuste(clave: str, defecto: str = "") -> str:
    return valor("SELECT valor FROM iw_ajustes WHERE clave=:c", c=clave) or defecto


def modo() -> str:
    m = ajuste("auto_modo", "apagado")
    return m if m in ("apagado", "simulacion", "activo") else "apagado"


def _hora(tarea: str) -> str:
    return (valor("SELECT value FROM tblconfiguration WHERE setting=:s", s=TAREAS[tarea][0]) or "").strip()[:5]


def _registrar(fecha: date, tarea: str, m: str, por: str) -> int | None:
    """Reserva la ejecución del día (si ya corrió, devuelve None)."""
    tablas()
    try:
        with engine.begin() as c:
            return c.execute(text("INSERT INTO iw_auto_ejecuciones (fecha, tarea, modo, inicio, por) VALUES (:f, :t, :m, NOW(), :p)"),
                             {"f": fecha, "t": tarea, "m": m, "p": por}).lastrowid
    except Exception:  # noqa: BLE001  (clave única: ya se ejecutó hoy)
        return None


def _cerrar(eid: int, cantidad: int, monto, detalle, error: str = ""):
    with engine.begin() as c:
        c.execute(text("UPDATE iw_auto_ejecuciones SET fin=NOW(), cantidad=:n, monto=:m, detalle=:d, error=:e WHERE id=:i"),
                  {"n": cantidad, "m": monto, "d": json.dumps(detalle, default=str, ensure_ascii=False), "e": error[:2000], "i": eid})


# ---------------------------------------------------------------- crear facturas
def _insertar_factura(x: dict) -> int:
    total = Decimal(x["total"])
    sub = (total / Decimal("1.18")).quantize(Decimal("0.01"))
    with engine.begin() as c:
        # no duplicar: si entre el cálculo y ahora alguien ya creó la del mismo vencimiento, se omite
        if c.execute(text("SELECT COUNT(*) FROM facturas WHERE idcliente=:c AND tipo=2 AND vencimiento=:v"),
                     {"c": x["cliente"], "v": x["vence"]}).scalar():
            return 0
        fid = c.execute(text("INSERT INTO facturas (legal, idcliente, emitido, vencimiento, pago, total, forma, estado, tipo, cobrado, "
                             "iva_igv, sub_total, impuesto, saldo, moneda, otros_impuestos) VALUES (0, :c, :e, :v, '0000-00-00', :t, '', "
                             "'No pagado', 2, 0, :igv, :sub, 'NO', 0, 1, '0;0;0')"),
                        {"c": x["cliente"], "e": x["emision"], "v": x["vence"], "t": total, "igv": total - sub, "sub": sub}).lastrowid
        for d_, m_ in x["lineas"]:
            c.execute(text("INSERT INTO facturaitems (idfactura, descripcion, cantidad, idalmacen, unidades, impuesto, block, impuesto911, "
                           "clave_invoice, tipoitem, montodescuento) VALUES (:f, :d, :m, 0, 1, 18, 1, 0, '81112100', 1, 0)"),
                      {"f": fid, "d": d_[:250], "m": m_})
        for pid_ in x.get("pendientes") or []:  # días de instalación sumados a esta factura
            c.execute(text("UPDATE iw_prorrateo_pendiente SET factura_id=:f WHERE id=:i"), {"f": fid, "i": pid_})
        c.execute(text("INSERT INTO logsistema (log, operador, idcliente, tipolog, data_cambios) VALUES (:l, 0, :c, 0, '')"),
                  {"l": f"Factura creada automáticamente Nº {fid} - S/ {total:.2f}".encode("latin-1", "replace").decode("latin-1"),
                   "c": x["cliente"]})
    return int(fid)


_CORRE = threading.Lock()  # una sola corrida de facturas a la vez (reloj y botón «Ejecutar»)


def factura_incompleta(fecha: date) -> dict | None:
    """La corrida real de facturas de ese día, si terminó con error o quedó a medias (p. ej. se reinició el servidor)."""
    return fila("SELECT id, error, fin FROM iw_auto_ejecuciones WHERE fecha=:f AND tarea='factura' AND modo='activo' "
                "AND (fin IS NULL OR COALESCE(error,'')<>'')", f=fecha)


def crear_facturas(fecha: date, m: str, por: str = "automático") -> dict:
    with _CORRE:
        return _crear_facturas(fecha, m, por)


def _crear_facturas(fecha: date, m: str, por: str) -> dict:
    eid, retoma = _registrar(fecha, "factura", m, por), False
    if eid is None and m == "activo" and fecha == date.today():
        x = factura_incompleta(fecha)  # se retoma: solo se crean las que faltan, nunca se duplica una ya creada
        if x:
            eid, retoma = int(x["id"]), True
    if eid is None:
        return {"omitido": "La tarea ya se ejecutó ese día en este modo"}
    from . import ciclo
    try:
        # día pasado: se reconstruye como estaba ese día (para comparar con lo que hizo MikroWISP)
        lista = ciclo.facturas_a_crear(fecha, historico=fecha < date.today())
        creadas, fallas = [], []
        if retoma:  # las que ya se habían creado antes del corte
            creadas = [{"cliente": x["idcliente"], "nombre": x["nombre"], "vence": x["vencimiento"], "total": x["total"], "factura": int(x["id"]),
                        "lineas": []} for x in filas("SELECT f.id, f.idcliente, u.nombre, f.vencimiento, f.total FROM facturas f JOIN usuarios u "
                                                     "ON u.id=f.idcliente WHERE f.tipo=2 AND f.emitido=:f ORDER BY f.id", f=fecha)]
        for x in lista:
            try:
                fid = _insertar_factura(x) if m == "activo" else 0
            except Exception as e:  # noqa: BLE001  (una factura con problema no frena a las demás)
                fallas.append(f"cliente {x['cliente']} {x['nombre']}: {type(e).__name__} {str(e)[:120]}")
                continue
            if m == "activo" and not fid:
                continue  # alguien ya creó la de ese vencimiento
            if fid:  # aviso de nueva factura (Mensajeria › Configuración de mensajes; no hace nada si los avisos están apagados)
                from . import notificar
                notificar.notificar("factura", int(x["cliente"]), fid)
            creadas.append({"cliente": x["cliente"], "nombre": x["nombre"], "vence": x["vence"], "total": x["total"], "factura": fid,
                            "lineas": [[d, m_] for d, m_ in x["lineas"]]})
        monto = sum((Decimal(x["total"]) for x in creadas), Decimal(0))
        error = f"{len(fallas)} factura(s) sin crear: " + " | ".join(fallas) if fallas else ""
        _cerrar(eid, len(creadas), monto, creadas, error)
        return {"cantidad": len(creadas), "monto": monto, **({"error": error} if error else {})}
    except Exception as e:  # noqa: BLE001
        _cerrar(eid, 0, 0, [], f"{type(e).__name__}: {e}")
        return {"error": str(e)}


_REINTENTOS: dict = {}  # fecha -> (cuántos, cuándo fue el último)


def reintentar_facturas(ahora: datetime) -> bool:
    """Si la facturación real de hoy falló o quedó a medias, se retoma sola cada 5 minutos (hasta 24 veces)."""
    if not factura_incompleta(ahora.date()):
        return False
    n, ult = _REINTENTOS.get(ahora.date(), (0, None))
    if n >= 24 or (ult and ahora - ult < timedelta(minutes=5)):
        return False
    _REINTENTOS[ahora.date()] = (n + 1, ahora)
    crear_facturas(ahora.date(), "activo")
    return True


# ---------------------------------------------------------------- corte
def aplicar_corte(fecha: date, m: str, por: str = "automático") -> dict:
    eid = _registrar(fecha, "corte", m, por)
    if eid is None:
        return {"omitido": "La tarea ya se ejecutó ese día en este modo"}
    from . import ciclo
    try:
        lista = ciclo.cortes_del_dia(fecha)
        con_mk = ajuste("auto_corte_mikrotik") == "on"
        hechos = []
        for r_ in lista:
            cid = int(r_["id"])
            mk = ""
            if m == "activo":
                with engine.begin() as c:
                    n = c.execute(text("UPDATE usuarios SET estado='SUSPENDIDO' WHERE id=:i AND estado='ACTIVO'"), {"i": cid}).rowcount
                    if n:
                        c.execute(text("UPDATE tblavisouser SET fecha_suspendido=NOW() WHERE cliente=:i"), {"i": cid})
                if not n:
                    continue
                __import__("inventawisp.radius", fromlist=["x"]).cliente_cambio_async(cid)  # RADIUS: grupo moroso y corte de la sesión abierta
                if con_mk:
                    from . import provision
                    mk = provision.seguro(provision.estado_cliente, cid, True) or ""
                from . import crud
                crud.log(cid, 0, f"Servicio Suspendido (corte automático: {int(r_['n'])} factura(s) vencida(s), deuda S/ {Decimal(r_['deuda']):.2f})"
                         + (f" | {mk}" if mk else (" (MikroTik sin cambios: corte en MikroTik desactivado)" if not con_mk else "")))
            if m == "activo":
                from . import notificar
                notificar.notificar("suspendido", cid)
            hechos.append({"cliente": cid, "nombre": r_["nombre"], "facturas": int(r_["n"]), "deuda": r_["deuda"], "mikrotik": mk})
        # CORTE AUTOMÁTICO PROMESA PAGO (como MikroWISP a las 02:30): promesas vencidas e impagas se vuelven a cortar
        from . import pagos
        for x in pagos.cerrar_promesas(m):
            hechos.append({"cliente": x["cliente"], "nombre": x["nombre"] + " (promesa vencida)", "facturas": 0, "deuda": 0, "mikrotik": x["mikrotik"]})
        _cerrar(eid, len(hechos), sum((Decimal(x["deuda"] or 0) for x in hechos), Decimal(0)), hechos)
        return {"cantidad": len(hechos)}
    except Exception as e:  # noqa: BLE001
        _cerrar(eid, 0, 0, [], f"{type(e).__name__}: {e}")
        return {"error": str(e)}


def ejecutar(tarea: str, fecha: date, m: str, por: str = "automático") -> dict:
    return crear_facturas(fecha, m, por) if tarea == "factura" else aplicar_corte(fecha, m, por)


# ---------------------------------------------------------------- reloj (hilo dentro de la app; un solo proceso uvicorn)
def _bucle():
    time.sleep(20)
    vuelta = 0
    while True:
        vuelta += 1
        if vuelta % 20 == 1:  # cada ~10 minutos: usuarios RADIUS al día (si está activado en Ajustes › Freeradius)
            try:
                from . import radius
                if radius.ajuste("radius_auto") == "on":
                    radius.sincronizar()
            except Exception:  # noqa: BLE001
                pass
            try:  # órdenes de recojo de equipos (retirados y suspendidos)
                from . import recojo
                recojo.barrido()
            except Exception:  # noqa: BLE001
                pass
        if vuelta % 4 == 1:  # cada ~2 minutos: recordatorio de cambios de equipo sin aprobar (30 min)
            try:
                from . import ordenes
                ordenes.recordar_cambios()
            except Exception:  # noqa: BLE001
                pass
        try:  # cola de correos (solo si está encendido el envío real en Ajustes › Servidor de correo)
            from . import envio_correo
            envio_correo.enviar_cola()
            envio_correo.leer_rebotes()  # cada 10 min, solo lectura
        except Exception:  # noqa: BLE001
            pass
        try:
            m = modo()
            if m != "apagado":
                ahora = datetime.now()
                for t in TAREAS:
                    h = _hora(t)
                    # corre en su hora o después (si la app estuvo apagada a esa hora, corre al volver, el mismo día)
                    if h and ahora.strftime("%H:%M") >= h and not valor(
                            "SELECT 1 FROM iw_auto_ejecuciones WHERE fecha=:f AND tarea=:t LIMIT 1", f=ahora.date(), t=t):
                        ejecutar(t, ahora.date(), m)  # solo si hoy aún no corrió (antes reintentaba cada 30 s contra la clave única)
                if m == "activo":
                    reintentar_facturas(ahora)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(30)


def iniciar():
    tablas()
    threading.Thread(target=_bucle, name="iw-facturacion-automatica", daemon=True).start()


def historial(limite: int = 60) -> list[dict]:
    tablas()
    return filas("SELECT id, fecha, tarea, modo, inicio, fin, cantidad, monto, error, por FROM iw_auto_ejecuciones ORDER BY id DESC LIMIT :n",
                 n=limite)


def detalle(eid: int) -> dict | None:
    tablas()
    x = fila("SELECT * FROM iw_auto_ejecuciones WHERE id=:i", i=eid)
    if x:
        x["items"] = json.loads(x["detalle"] or "[]")
    return x


def comparar(eid: int) -> dict | None:
    """Para una simulación de facturas: qué hizo MikroWISP ese día (facturas tipo 2 emitidas esa fecha)."""
    x = detalle(eid)
    if not x or x["tarea"] != "factura":
        return None
    real = {int(r["idcliente"]): r for r in filas("SELECT id, idcliente, total FROM facturas WHERE tipo=2 AND emitido=:f", f=x["fecha"])}
    sim = {int(i["cliente"]): i for i in x["items"]}
    filas_ = []
    for cid in sorted(set(real) | set(sim)):
        r_, s_ = real.get(cid), sim.get(cid)
        tr = Decimal(r_["total"]) if r_ else None
        ts = Decimal(str(s_["total"])) if s_ else None
        estado = "igual" if (tr is not None and ts is not None and tr == ts) else ("solo_mw" if ts is None else ("solo_iw" if tr is None else "distinto"))
        filas_.append({"cliente": cid, "nombre": (s_ or {}).get("nombre") or valor("SELECT nombre FROM usuarios WHERE id=:i", i=cid),
                       "mw": tr, "iw": ts, "estado": estado, "factura_mw": int(r_["id"]) if r_ else None})
    return {"fecha": x["fecha"], "filas": filas_, "iguales": sum(1 for f in filas_ if f["estado"] == "igual"),
            "distintos": [f for f in filas_ if f["estado"] != "igual"]}
