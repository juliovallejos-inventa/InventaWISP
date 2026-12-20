"""Comisiones por venta y gestión comercial (Julio 19/12).

- Configuración ERP › Comisiones: por cada plan ACTIVO, monto fijo (S/) o porcentaje (%) para venta nueva, portabilidad,
  migración, recuperación y cambio de plan. El % es sobre el precio del plan; en cambio de plan, sobre la diferencia.
  Permiso crm/comisiones/config (admin y jefe de ventas).
- La preventa guarda el monto vigente al registrarla (com_modo, com_monto) y solo suma cuando queda INSTALADA.
- Recuperación: el cliente vuelve 4 meses o más después de su suspensión o retiro. Cambio de plan: solo subir de plan.
  El coordinador las registra al cambiar el plan o activar al cliente (permiso crm/comisiones/gestion).
- ERP › Ventas › Comisiones: por semanas de corte del mes o rango de fechas (crm/comisiones/ver: cada uno ve lo suyo y su equipo; crm/comisiones/todas: todos y filtro por rol).
"""
from datetime import date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from .db import engine, fila, filas, valor, una_vez

r = APIRouter()
BASE = "/erp/comisiones"
MODOS = {"nueva": "Venta nueva", "portabilidad": "Portabilidad", "migracion": "Migración", "recuperacion": "Recuperación",
         "cambio_plan": "Cambio de plan", "administrativa": "Venta administrativa", "externo": "Vendedor externo"}
ROLES_VENTAS = ("vendedor", "supervisor", "jefe_ventas")  # Julio 20/12: área de ventas usa las columnas normales; externos su columna; el resto «Venta administrativa»


def grupo_vendedor(rol, modalidad) -> str:
    """Julio 19/12: vendedor externo (modalidad Externo) cobra su propia comisión; quien no es del área de ventas
    cobra «Venta administrativa»; vendedores, supervisores y jefe de ventas internos usan las columnas normales."""
    if (modalidad or "").strip().lower() == "externo":
        return "externo"
    if rol and rol not in ROLES_VENTAS:
        return "administrativa"
    return ""


def es_administrativo(personal_id) -> str:
    if not personal_id:
        return ""
    x = fila("SELECT rol, modalidad FROM iw_crm_personal WHERE id=:i", i=int(personal_id))
    return grupo_vendedor(x["rol"], x["modalidad"]) if x else ""
GRUPOS = {"ventas": "Ventas", "recuperacion": "Recuperaciones", "cambio_plan": "Cambios de plan"}
DIAS_RECUPERA = 120  # 4 meses


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_com_plan (perfil_id INT NOT NULL, modo VARCHAR(14) NOT NULL, tipo CHAR(1) NOT NULL DEFAULT 'S', "
                       "valor DECIMAL(10,2) NOT NULL DEFAULT 0, actualizado DATETIME NULL, op INT NOT NULL DEFAULT 0, PRIMARY KEY (perfil_id, modo))"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_com_plan_log (id INT AUTO_INCREMENT PRIMARY KEY, fecha DATETIME DEFAULT CURRENT_TIMESTAMP, "
                       "op INT NOT NULL DEFAULT 0, perfil_id INT NOT NULL, modo VARCHAR(14) NOT NULL, antes VARCHAR(30) NOT NULL DEFAULT '', "
                       "despues VARCHAR(30) NOT NULL DEFAULT '')"))
        c.execute(text("ALTER TABLE iw_com_plan_log MODIFY antes VARCHAR(60) NOT NULL DEFAULT '', MODIFY despues VARCHAR(60) NOT NULL DEFAULT ''"))
        # Julio 19/12: escala mensual: desde la venta Nº desde_n del mes (por vendedor) se paga valor2
        c.execute(text("ALTER TABLE iw_com_plan ADD COLUMN IF NOT EXISTS desde_n INT NULL"))
        c.execute(text("ALTER TABLE iw_com_plan ADD COLUMN IF NOT EXISTS valor2 DECIMAL(10,2) NULL"))
        # Julio 19/12: la configuración se guarda por mes (AAAA-MM); lo anterior queda como diciembre 2026
        c.execute(text("ALTER TABLE iw_com_plan ADD COLUMN IF NOT EXISTS mes CHAR(7) NOT NULL DEFAULT ''"))
        c.execute(text("UPDATE iw_com_plan SET mes='2026-12' WHERE mes=''"))
        pk = [x[0] for x in c.execute(text("SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA=DATABASE() "
                                           "AND TABLE_NAME='iw_com_plan' AND CONSTRAINT_NAME='PRIMARY'"))]
        if "mes" not in pk:
            c.execute(text("ALTER TABLE iw_com_plan DROP PRIMARY KEY, ADD PRIMARY KEY (perfil_id, modo, mes)"))
        c.execute(text("ALTER TABLE iw_com_plan_log ADD COLUMN IF NOT EXISTS mes CHAR(7) NOT NULL DEFAULT ''"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_comisiones (id INT AUTO_INCREMENT PRIMARY KEY, modo VARCHAR(14) NOT NULL, "
                       "login_id INT NOT NULL DEFAULT 0, cliente_id INT NOT NULL DEFAULT 0, servicio_id INT NOT NULL DEFAULT 0, "
                       "perfil_ant INT NOT NULL DEFAULT 0, perfil_id INT NOT NULL DEFAULT 0, monto DECIMAL(10,2) NOT NULL DEFAULT 0, "
                       "fecha DATE NOT NULL, origen VARCHAR(40) NOT NULL DEFAULT '', nota VARCHAR(255) NOT NULL DEFAULT '', "
                       "estado VARCHAR(10) NOT NULL DEFAULT 'vigente', creado DATETIME DEFAULT CURRENT_TIMESTAMP, creado_por INT NOT NULL DEFAULT 0, "
                       "KEY f (fecha), KEY c (cliente_id))"))
        c.execute(text("ALTER TABLE iw_erp_ventas ADD COLUMN IF NOT EXISTS com_modo VARCHAR(14) NOT NULL DEFAULT ''"))
        c.execute(text("ALTER TABLE iw_erp_ventas ADD COLUMN IF NOT EXISTS com_monto DECIMAL(10,2) NULL"))


def _op(request) -> int:
    return int((request.state.op or {}).get("id") or 0)


def _puede(request, k: str) -> bool:
    from . import acceso
    return acceso.puede_permiso(request.state.op, "crm/comisiones/" + k)


def mes_de(d=None) -> str:
    d = d or date.today()
    if isinstance(d, str):
        return d[:7]
    return f"{d.year:04d}-{d.month:02d}"


def mes_vigente(mes: str = "") -> str:
    """Mes cuya configuración rige para `mes`: el mismo si tiene, si no el último anterior configurado."""
    tablas()
    return valor("SELECT MAX(mes) FROM iw_com_plan WHERE mes<=:m", m=mes or mes_de()) or ""


def config(mes: str = "", exacto: bool = False) -> dict:
    tablas()
    mes = mes or mes_de()
    m = mes if exacto else mes_vigente(mes)
    return {(int(x["perfil_id"]), x["modo"]): x for x in filas("SELECT * FROM iw_com_plan WHERE mes=:m", m=m)}


def calcular(perfil_id: int, modo: str, perfil_ant: int = 0, conf: dict | None = None, n_mes: int = 0) -> Decimal:
    """Monto en soles según la configuración vigente. 0 si no hay configuración o si el cambio de plan no sube de precio."""
    if not perfil_id or modo not in MODOS:
        return Decimal("0")
    conf = conf if conf is not None else config()
    precio = Decimal(str(valor("SELECT costo FROM perfiles WHERE id=:i", i=perfil_id) or 0))
    base = precio
    if modo == "cambio_plan":
        ant = Decimal(str(valor("SELECT costo FROM perfiles WHERE id=:i", i=perfil_ant) or 0)) if perfil_ant else Decimal("0")
        base = precio - ant
        if base <= 0:
            return Decimal("0")
    x = conf.get((int(perfil_id), modo))
    if not x:
        return Decimal("0")
    v = Decimal(str(x["valor"] or 0))
    if n_mes and x.get("desde_n") and x.get("valor2") is not None and n_mes >= int(x["desde_n"]):
        v = Decimal(str(x["valor2"]))
    return (base * v / 100).quantize(Decimal("0.01")) if x["tipo"] == "P" else v


def es_recuperacion(dni: str = "", cliente_id: int = 0) -> bool:
    """Ya fue cliente y se fue (suspensión o retiro) hace 4 meses o más."""
    if not dni and not cliente_id:
        return False
    w, p = ("u.id=:c", {"c": int(cliente_id)}) if cliente_id else ("u.cedula=:d", {"d": dni})
    for x in filas(f"SELECT u.estado, a.fecha_suspendido, a.fecha_retirado FROM usuarios u LEFT JOIN tblavisouser a ON a.cliente=u.id WHERE {w}", **p):
        if x["estado"] == "ACTIVO":
            return False
        fechas = [f for f in (x["fecha_retirado"], x["fecha_suspendido"]) if f and str(f) > "1971"]
        if fechas:
            f = min(fechas)
            f = f.date() if isinstance(f, datetime) else f
            if (date.today() - f).days >= DIAS_RECUPERA:
                return True
    return False


def modo_venta(tipo: str, dni: str = "") -> str:
    if tipo == "portabilidad":
        return "portabilidad"
    if tipo == "migracion":
        return "migracion"
    return "recuperacion" if es_recuperacion(dni=dni) else "nueva"


def para_venta(d: dict) -> dict:
    """Columnas de comisión que se guardan en la venta al registrarla o editarla."""
    tablas()
    m = es_administrativo(d.get("vendedor_id")) or modo_venta(d.get("tipo") or "", d.get("dni") or "")
    return {"com_modo": m, "com_monto": calcular(int(d.get("perfil_id") or 0), m)}


# ---------------------------------------------------------------- configuración
def _planes():
    return filas("SELECT id, plan, costo FROM perfiles WHERE is_disabled=0 ORDER BY costo, plan")


def modos_config(request) -> dict:
    """Julio 20/12: el jefe de ventas configura todo menos «Venta administrativa»; esa columna la ve y edita solo el admin
    o quien tenga crm/comisiones/config_admin."""
    from . import acceso
    if acceso.es_libre(request.state.op) or _puede(request, "config_admin"):
        return dict(MODOS)
    return {k: v for k, v in MODOS.items() if k != "administrativa"}


@r.get(BASE + "/config")
def ver_config(request: Request, mes: str = ""):
    from .ventas_campo import _pagina
    tablas()
    mes = mes[:7] if mes and len(mes) >= 7 else mes_de()
    conf = config(mes)
    vig = mes_vigente(mes)
    planes = _planes()
    modos = modos_config(request)
    from . import promociones
    promociones.tablas()
    promos = {int(x["idperfil"]): x for x in filas("SELECT * FROM iw_promociones WHERE es_plan=1")}
    for p in planes:
        pr = promos.get(int(p["id"]))
        p["promo"] = promociones.texto_condicion(pr) if pr else ""
        p["c"] = {m: conf.get((int(p["id"]), m)) for m in modos}
        p["falta"] = not any(p["c"].values())
    return _pagina(request, "erp_com_config.html", titulo="Configurar comisiones", planes=planes, modos=modos, puede=_puede(request, "config"),
                   mes=mes, vigente=vig, anios=list(range(2026, max(date.today().year + 1, int(mes[:4])) + 1)), meses=[x["mes"] for x in filas("SELECT DISTINCT mes FROM iw_com_plan ORDER BY mes DESC")])


@r.post(BASE + "/config")
async def guardar_config(request: Request):
    from .ventas_campo import _ir
    if not _puede(request, "config"):
        return _ir(BASE + "/config", error="No tienes permiso para configurar comisiones")
    tablas()
    f = await request.form()
    mes = str(f.get("mes") or "")[:7] or mes_de()
    conf = config(mes, exacto=True)
    n = 0
    modos = modos_config(request)  # lo que no ve, no lo toca
    with engine.begin() as c:
        for p in _planes():
            for m in modos:
                k = f"{p['id']}_{m}"
                raw = str(f.get(k + "_v") or "").replace(",", ".").strip()
                tipo = "P" if f.get(k + "_t") == "P" else "S"
                try:
                    v = Decimal(raw) if raw else None
                except Exception:  # noqa: BLE001
                    return _ir(BASE + f"/config?mes={mes}", error=f"Valor no válido en {p['plan']} ({MODOS[m]})")
                if v is not None and (v < 0 or (tipo == "P" and v > 100)):
                    return _ir(BASE + f"/config?mes={mes}", error=f"Valor fuera de rango en {p['plan']} ({MODOS[m]})")
                rn = str(f.get(k + "_n") or "").strip()
                r2 = str(f.get(k + "_v2") or "").replace(",", ".").strip()
                try:
                    dn = int(rn) if rn else None
                    v2 = Decimal(r2) if r2 else None
                except Exception:  # noqa: BLE001
                    return _ir(BASE + f"/config?mes={mes}", error=f"Escala no válida en {p['plan']} ({MODOS[m]})")
                if not dn:
                    dn = v2 = None  # 0 o vacío = sin escala
                if (dn is None) != (v2 is None) or (dn is not None and dn < 2) or (v2 is not None and (v2 < 0 or (tipo == "P" and v2 > 100))):
                    return _ir(BASE + f"/config?mes={mes}", error=f"En {p['plan']} ({MODOS[m]}) la escala necesita «desde la venta Nº» (2 o más) y su monto")
                if v is None:
                    dn = v2 = None
                ant = conf.get((int(p["id"]), m))
                antes = (f"{ant['tipo']}{ant['valor']}" + (f" desde{ant['desde_n']}:{Decimal(str(ant['valor2'])):.2f}" if ant.get("desde_n") else "")) if ant else ""
                despues = (f"{tipo}{v:.2f}" + (f" desde{dn}:{v2:.2f}" if dn else "")) if v is not None else ""
                if antes == despues:
                    continue
                if v is None:
                    c.execute(text("DELETE FROM iw_com_plan WHERE perfil_id=:p AND modo=:m AND mes=:mes"), {"p": p["id"], "m": m, "mes": mes})
                else:
                    c.execute(text("REPLACE INTO iw_com_plan (perfil_id, modo, mes, tipo, valor, desde_n, valor2, actualizado, op) "
                                   "VALUES (:p,:m,:mes,:t,:v,:dn,:v2,NOW(),:o)"),
                              {"p": p["id"], "m": m, "mes": mes, "t": tipo, "v": v, "dn": dn, "v2": v2, "o": _op(request)})
                c.execute(text("INSERT INTO iw_com_plan_log (op, perfil_id, modo, mes, antes, despues) VALUES (:o,:p,:m,:mes,:a,:d)"),
                          {"o": _op(request), "p": p["id"], "m": m, "mes": mes, "a": antes, "d": despues})
                n += 1
    return _ir(BASE + f"/config?mes={mes}", ok=f"Comisiones de {mes[5:]}/{mes[:4]} guardadas ({n} cambio{'s' if n != 1 else ''})")


@r.post(BASE + "/config/copiar")
async def copiar_mes(request: Request):
    """Copia al mes elegido la configuración del último mes anterior que tenga (reemplaza la del mes elegido)."""
    from .ventas_campo import _ir
    if not _puede(request, "config"):
        return _ir(BASE + "/config", error="No tienes permiso para configurar comisiones")
    tablas()
    f = await request.form()
    mes = str(f.get("mes") or "")[:7] or mes_de()
    ant = valor("SELECT MAX(mes) FROM iw_com_plan WHERE mes<:m", m=mes)
    if not ant:
        return _ir(BASE + f"/config?mes={mes}", error="No hay un mes anterior con comisiones para copiar")
    with engine.begin() as c:
        solo = "" if "administrativa" in modos_config(request) else " AND modo<>'administrativa'"  # sin permiso no toca esa columna
        c.execute(text("DELETE FROM iw_com_plan WHERE mes=:m" + solo), {"m": mes})
        n = c.execute(text("INSERT INTO iw_com_plan (perfil_id, modo, mes, tipo, valor, desde_n, valor2, actualizado, op) "
                           "SELECT perfil_id, modo, :m, tipo, valor, desde_n, valor2, NOW(), :o FROM iw_com_plan WHERE mes=:a" + solo),
                      {"m": mes, "a": ant, "o": _op(request)}).rowcount
        c.execute(text("INSERT INTO iw_com_plan_log (op, perfil_id, modo, mes, antes, despues) VALUES (:o,0,'copia',:m,:a,'copiado')"),
                  {"o": _op(request), "m": mes, "a": ant})
    return _ir(BASE + f"/config?mes={mes}", ok=f"Copiadas {n} comisiones de {ant[5:]}/{ant[:4]} a {mes[5:]}/{mes[:4]}")


@r.get(BASE + "/calc.json")
def calc_json(request: Request, perfil: int = 0, tipo: str = "", dni: str = ""):
    tablas()
    m = modo_venta(tipo, "".join(ch for ch in dni if ch.isalnum())[:20])
    return JSONResponse({"modo": m, "modo_txt": MODOS[m], "monto": f"{calcular(perfil, m):.2f}"})


# ---------------------------------------------------------------- gestión comercial (coordinador)
def sugerencia(cid: int, gc: str, sid: int = 0, ant: int = 0) -> dict | None:
    """Datos de la pregunta «¿fue gestión comercial?» que se muestra en la ficha del cliente."""
    if gc not in ("cambio_plan", "recuperacion"):
        return None
    tablas()
    s = fila("SELECT id, idperfil FROM tblservicios WHERE id=:s AND idcliente=:c", s=sid, c=cid) if sid else \
        fila("SELECT id, idperfil FROM tblservicios WHERE idcliente=:c ORDER BY id LIMIT 1", c=cid)
    if not s:
        return None
    if valor("SELECT COUNT(*) FROM iw_comisiones WHERE cliente_id=:c AND servicio_id=:s AND modo=:m AND estado='vigente' AND fecha=CURDATE()",
             c=cid, s=s["id"], m=gc):
        return None
    pid = int(s["idperfil"] or 0)
    monto = calcular(pid, gc, ant)
    planes = {int(x["id"]): x["plan"] for x in filas("SELECT id, plan FROM perfiles WHERE id IN (:a,:b)", a=pid, b=ant or 0)}
    return {"modo": gc, "modo_txt": MODOS[gc], "sid": int(s["id"]), "perfil": pid, "ant": int(ant or 0), "monto": monto,
            "plan": planes.get(pid, ""), "plan_ant": planes.get(int(ant or 0), "")}


@r.post(BASE + "/gestion")
async def registrar_gestion(request: Request):
    from .ventas_campo import _ir
    f = await request.form()
    cid = int(f.get("cid") or 0)
    volver = f"/clientes/{cid}" if cid else "/clientes"
    if not _puede(request, "gestion"):
        return _ir(volver, error="No tienes permiso para registrar gestiones comerciales")
    s = sugerencia(cid, str(f.get("modo") or ""), int(f.get("sid") or 0), int(f.get("ant") or 0))
    if not s:
        return _ir(volver, error="Esa gestión ya está registrada o el servicio no existe")
    quien = int(f.get("login_id") or 0) or _op(request)
    origen = str(f.get("origen") or "")[:40]
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_comisiones (modo, login_id, cliente_id, servicio_id, perfil_ant, perfil_id, monto, fecha, origen, nota, creado_por) "
                       "VALUES (:m,:l,:c,:s,:a,:p,:mo,CURDATE(),:o,:n,:cp)"),
                  {"m": s["modo"], "l": quien, "c": cid, "s": s["sid"], "a": s["ant"], "p": s["perfil"], "mo": s["monto"], "o": origen,
                   "n": " ".join(str(f.get("nota") or "").split())[:255], "cp": _op(request)})
    from . import crud
    crud.log(cid, _op(request), f"Gestión comercial registrada: {s['modo_txt']}" + (f" de {s['plan_ant']}" if s["plan_ant"] else "")
             + f" a {s['plan']} · comisión S/ {s['monto']:.2f}")
    return _ir(volver, ok=f"{s['modo_txt']} registrada · comisión S/ {s['monto']:.2f}")


@r.post(BASE + "/{gid:int}/anular")
async def anular_gestion(request: Request, gid: int):
    from .ventas_campo import _ir
    if not _puede(request, "config"):
        return _ir(BASE, error="No tienes permiso")
    with engine.begin() as c:
        c.execute(text("UPDATE iw_comisiones SET estado='anulada' WHERE id=:i"), {"i": gid})
    return _ir(request.headers.get("referer") or BASE, ok="Comisión anulada")


# ---------------------------------------------------------------- reporte
def _alcance(request):
    """None = todos; si no, lista de login_id y de personal_id visibles (supervisor: su equipo)."""
    from . import acceso, ventas_campo as vc
    op = request.state.op or {}
    # Julio 20/12: solo el admin (o quien tenga crm/comisiones/todas) ve a todos y filtra por rol. Jefe de ventas, supervisor
    # y coordinador ven solo lo suyo y su equipo, aunque puedan configurar comisiones.
    if acceso.es_libre(op) or int(op.get("id") or 0) == 1 or _puede(request, "todas"):
        return None
    yo_login = int(op.get("id") or 0)
    me = vc.yo(request)
    if not me:
        return set(), {yo_login}
    ids = set(vc.equipo_de(int(me["id"]))) | {int(me["id"])}
    logins = {int(x["operador_id"]) for x in filas("SELECT id, operador_id FROM iw_crm_personal WHERE operador_id IS NOT NULL")
              if int(x["id"]) in ids and x["operador_id"]} | {yo_login}
    return ids, logins


def _n_mes(vendedor_id, instalado, vid, cache) -> int:
    """Número de la venta instalada dentro del mes calendario para ese vendedor (1 = la primera del mes)."""
    if not vendedor_id or not instalado:
        return 0
    d = instalado.date() if isinstance(instalado, datetime) else instalado
    k = (int(vendedor_id), d.year, d.month)
    if k not in cache:
        ini = date(d.year, d.month, 1)
        fin = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        orden = filas("SELECT id FROM iw_erp_ventas WHERE vendedor_id=:v AND estado='instalada' AND instalado>=:a AND instalado<:b "
                      "ORDER BY instalado, id", v=k[0], a=ini, b=fin)
        cache[k] = {int(x["id"]): i + 1 for i, x in enumerate(orden)}
    return cache[k].get(int(vid), 0)


def datos(request, desde: date, hasta: date, grupo: str = ""):
    tablas()
    confs = {}
    cache_n = {}
    alc = _alcance(request)
    filas_ = []
    if grupo in ("", "ventas", "recuperacion"):
        for v in filas("SELECT v.id, v.vendedor_id, v.nombre, v.dni, v.tipo, v.perfil_id, v.com_modo, v.com_monto, v.instalado, v.cliente_id, "
                       "p.nombre vendedor, p.rol vrol, p.modalidad vmod, COALESCE(ps.plan, pf.plan) plan, COALESCE(sv.costo, v.precio) pago, sv.idperfil sv_perfil "
                       "FROM iw_erp_ventas v LEFT JOIN iw_crm_personal p ON p.id=v.vendedor_id "
                       "LEFT JOIN perfiles pf ON pf.id=v.perfil_id LEFT JOIN tblservicios sv ON sv.id=v.servicio_id "
                       "LEFT JOIN perfiles ps ON ps.id=sv.idperfil WHERE v.estado='instalada' AND DATE(v.instalado) BETWEEN :d AND :h",
                       d=desde, h=hasta):
            if alc is not None and int(v["vendedor_id"] or 0) not in alc[0]:
                continue
            m = v["com_modo"] or {"portabilidad": "portabilidad", "migracion": "migracion"}.get(v["tipo"] or "", "nueva")
            if v["vendedor_id"]:
                m = grupo_vendedor(v["vrol"], v["vmod"]) or m
            g = "recuperacion" if m == "recuperacion" else "ventas"
            if grupo and g != grupo:
                continue
            # Julio 19/12: si corrigen el plan del servicio instalado, la comisión sigue al plan real del servicio
            pid_real = int(v["sv_perfil"] or 0) or int(v["perfil_id"] or 0)
            n_mes = _n_mes(v["vendedor_id"], v["instalado"], v["id"], cache_n)
            mv = mes_de(v["instalado"].date() if isinstance(v["instalado"], datetime) else v["instalado"])
            if mv not in confs:
                confs[mv] = config(mv)
            conf = confs[mv]
            xc = conf.get((pid_real, m)) or {}
            escala = bool(xc.get("desde_n") and n_mes >= int(xc["desde_n"]))
            if v["com_monto"] is not None and pid_real == int(v["perfil_id"] or 0) and (v["com_modo"] or "") == m and not escala:
                monto = v["com_monto"]
            else:
                monto = calcular(pid_real, m, conf=conf, n_mes=n_mes)
            filas_.append({"grupo": g, "modo": m, "quien": (v["vendedor"] or "Sin vendedor").title(), "rol": "Ventas", "fecha": v["instalado"].date()
                           if isinstance(v["instalado"], datetime) else v["instalado"], "ref": f"Venta Nº {v['id']}", "url": f"/erp/campo/{v['id']}",
                           "cliente": v["nombre"], "plan": v["plan"] or "", "plan_ant": "", "monto": Decimal(str(monto or 0)), "gid": 0,
                           "pago": v["pago"], "n_mes": n_mes, "escala": escala, "cid": int(v["cliente_id"] or 0),
                           "prol": v["vrol"] or ""})
    if grupo in ("", "recuperacion", "cambio_plan"):
        for x in filas("SELECT g.*, l.nombre quien, u.nombre cliente, pf.plan, pa.plan plan_ant, sv.costo pago, "
                       "(SELECT pp.rol FROM iw_crm_personal pp WHERE pp.operador_id=g.login_id LIMIT 1) prol FROM iw_comisiones g LEFT JOIN login l ON l.id=g.login_id "
                       "LEFT JOIN tblservicios sv ON sv.id=g.servicio_id "
                       "LEFT JOIN usuarios u ON u.id=g.cliente_id LEFT JOIN perfiles pf ON pf.id=g.perfil_id LEFT JOIN perfiles pa ON pa.id=g.perfil_ant "
                       "WHERE g.estado='vigente' AND g.fecha BETWEEN :d AND :h", d=desde, h=hasta):
            if grupo and x["modo"] != grupo:
                continue
            if alc is not None and int(x["login_id"] or 0) not in alc[1]:
                continue
            filas_.append({"grupo": x["modo"], "modo": x["modo"], "quien": (x["quien"] or "—").title(), "rol": "Gestión", "fecha": x["fecha"],
                           "ref": MODOS[x["modo"]] + (f" · {x['origen']}" if x["origen"] else ""), "url": f"/clientes/{x['cliente_id']}",
                           "cliente": x["cliente"] or "", "plan": x["plan"] or "", "plan_ant": x["plan_ant"] or "",
                           "monto": Decimal(str(x["monto"] or 0)), "gid": int(x["id"]), "pago": x["pago"], "cid": int(x["cliente_id"] or 0), "prol": x["prol"] or ""})
    filas_.sort(key=lambda z: (z["quien"], z["fecha"]))
    return filas_


def _periodos(anio, mes, desde, hasta):
    from .crm import _semanas
    if desde and hasta:
        d1, d2 = date.fromisoformat(desde), date.fromisoformat(hasta)
        if d2 < d1:
            d1, d2 = d2, d1
        return d1, d2, [{"n": 1, "ini": d1, "fin": d2, "label": f"{d1:%d/%m} al {d2:%d/%m}"}]
    sem = _semanas(anio, mes)
    return sem[0]["ini"], sem[-1]["fin"], [{"n": s["n"], "ini": s["ini"], "fin": s["fin"], "label": f"Sem {s['n']} · {s['ini'].day}-{s['fin'].day}"} for s in sem]


def _roles_sel(request):
    """Julio 19/12: filtro por rol del ERP (uno o varios); sin selección = todos."""
    from . import rrhh
    todos = {"": "Sin rol", **rrhh.ROLES}
    if _alcance(request) is not None:  # sin «ver todas» no hay filtro de roles: ve su equipo completo
        return todos, list(todos)
    sel = [x for x in request.query_params.getlist("rol") if x in todos]
    return todos, (sel or list(todos))


@r.get(BASE)
def reporte(request: Request, anio: int = 0, mes: int = 0, desde: str = "", hasta: str = "", grupo: str = ""):
    from .ventas_campo import _pagina
    from .crm import MESES
    hoy = date.today()
    anio, mes = anio or hoy.year, mes or hoy.month
    grupo = grupo if grupo in GRUPOS else ""
    try:
        d1, d2, per = _periodos(anio, mes, desde, hasta)
    except ValueError:
        d1, d2, per = _periodos(anio, mes, "", "")
        desde = hasta = ""
    roles, rsel = _roles_sel(request)
    rows = [x for x in datos(request, d1, d2, grupo) if x.get("prol", "") in rsel]
    gente = {}
    for x in rows:
        g = gente.setdefault(x["quien"], {"quien": x["quien"], "sem": {p["n"]: [0, Decimal("0")] for p in per}, "n": 0, "total": Decimal("0"),
                                          "por": {k: [0, Decimal("0")] for k in GRUPOS}, "det": {p["n"]: [] for p in per}})
        for p in per:
            if p["ini"] <= x["fecha"] <= p["fin"]:
                g["sem"][p["n"]][0] += 1
                g["sem"][p["n"]][1] += x["monto"]
                g["det"][p["n"]].append(x)
        g["n"] += 1
        g["total"] += x["monto"]
        g["por"][x["grupo"]][0] += 1
        g["por"][x["grupo"]][1] += x["monto"]
    lista = sorted(gente.values(), key=lambda g: -g["total"])
    tot_sem = {p["n"]: sum((g["sem"][p["n"]][1] for g in lista), Decimal("0")) for p in per}
    por_modo = {}
    for x in rows:
        a = por_modo.setdefault(x["modo"], [0, Decimal("0")])
        a[0] += 1
        a[1] += x["monto"]
    return _pagina(request, "erp_com_reporte.html", titulo="Comisiones", lista=lista, per=per, tot_sem=tot_sem, total=sum((g["total"] for g in lista), Decimal("0")),
                   n=len(rows), por_modo=por_modo, modos=MODOS, grupos=GRUPOS, grupo=grupo, anio=anio, mes=mes, meses=MESES, desde=desde, hasta=hasta,
                   anios=list(range(hoy.year - 2, hoy.year + 1)), puede_conf=_puede(request, "config"),
                   sin_conf=not config(), alcance_equipo=_alcance(request) is not None, roles=roles, rsel=rsel)


@r.get(BASE + ".csv")
def reporte_csv(request: Request, anio: int = 0, mes: int = 0, desde: str = "", hasta: str = "", grupo: str = ""):
    import csv
    import io
    hoy = date.today()
    d1, d2, _ = _periodos(anio or hoy.year, mes or hoy.month, desde, hasta)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Persona", "Fecha", "Tipo", "Referencia", "Cliente", "Plan anterior", "Plan", "Paga al mes S/", "Comisión S/"])
    _, rsel = _roles_sel(request)
    for x in datos(request, d1, d2, grupo if grupo in GRUPOS else ""):
        if x.get("prol", "") not in rsel:
            continue
        w.writerow([x["quien"], x["fecha"].strftime("%d/%m/%Y"), MODOS[x["modo"]], x["ref"], x["cliente"], x["plan_ant"], x["plan"], f"{float(x['pago'] or 0):.2f}".replace(".", ","), f"{x['monto']:.2f}".replace(".", ",")])
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="comisiones_{d1:%Y%m%d}_{d2:%Y%m%d}.csv"'})
