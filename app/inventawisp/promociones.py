"""Planes promocionales (Servicios › Promociones), pedido de Julio 2026-12-03.

Una promoción da un precio especial durante los primeros N meses del servicio y puede exigir una permanencia mínima
(6, 12… meses). Al asignarla a un servicio se copian sus condiciones (cambiar la promoción después no afecta a los
servicios que ya la tienen). En cada factura mensual del ciclo se agrega una línea de descuento («Descuento promoción…
mes 2 de 3») mientras dure; cuando termina, la factura vuelve sola al monto normal del plan.

Tipos: precio  = precio final del mes (S/ 50 en vez de S/ 80 → descuento 30)
       porcentaje = % de descuento sobre el costo del servicio
       monto  = descuento fijo en soles
El mes 1 es el primer mes completo facturado: si se instala el 15/11, el mes 1 es diciembre (noviembre va en la factura
prorrateada de la instalación).
"""
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()
TIPOS = [("precio", "Precio especial (S/ por mes)"), ("porcentaje", "Descuento en %"), ("monto", "Descuento fijo (S/)")]
# OSIPTEL (Condiciones de Uso) suele limitar el plazo forzoso a 6 meses: 6 es el valor por defecto, pero se puede
# indicar otro número porque la norma puede variar (decisión de Julio 2026-12-03).
MAX_PERMANENCIA = 6
PERMANENCIA = [("0", "Sin permanencia"), ("3", "3 meses"), ("6", "6 meses")]


def validar_permanencia(meses) -> int:
    m = int(meses if str(meses or "").strip() != "" else MAX_PERMANENCIA)
    if m < 0 or m > 60:
        raise ValueError("El contrato debe estar entre 0 y 60 meses")
    return m
_LISTO = False


def tablas():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_promociones (id INT AUTO_INCREMENT PRIMARY KEY, nombre VARCHAR(100) NOT NULL, "
                       "tipo VARCHAR(12) NOT NULL DEFAULT 'precio', valor DECIMAL(10,2) NOT NULL DEFAULT 0, meses INT NOT NULL DEFAULT 1, "
                       "permanencia INT NOT NULL DEFAULT 0, idperfil INT NOT NULL DEFAULT 0, vigente_hasta DATE NULL, "
                       "activo TINYINT NOT NULL DEFAULT 1, descripcion VARCHAR(250) NOT NULL DEFAULT '', creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))
        c.execute(text("ALTER TABLE iw_promociones ADD COLUMN IF NOT EXISTS es_plan TINYINT NOT NULL DEFAULT 0"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_servicio_promo (servicio_id INT PRIMARY KEY, idcliente INT NOT NULL, promo_id INT NOT NULL, "
                       "nombre VARCHAR(100) NOT NULL, tipo VARCHAR(12) NOT NULL, valor DECIMAL(10,2) NOT NULL, meses INT NOT NULL, "
                       "inicio DATE NOT NULL, permanencia INT NOT NULL DEFAULT 0, fin_permanencia DATE NULL, operador INT NOT NULL DEFAULT 0, "
                       "creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY (idcliente))"))
    _LISTO = True


def _primer_mes(inicio: date) -> date:
    return inicio if inicio.day == 1 else (inicio.replace(day=1) + timedelta(days=32)).replace(day=1)


def _sumar_meses(d: date, n: int) -> date:
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    import calendar
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def mes_de(sp: dict, periodo_ini: date) -> int:
    """Número de mes de la promoción para el periodo facturado (1 = primer mes completo)."""
    p = _primer_mes(sp["inicio"])
    return (periodo_ini.year - p.year) * 12 + periodo_ini.month - p.month + 1


def descuento(sp: dict, costo: Decimal) -> Decimal:
    v = Decimal(sp["valor"] or 0)
    if sp["tipo"] == "precio":
        d = costo - v
    elif sp["tipo"] == "porcentaje":
        d = costo * v / 100
    else:
        d = v
    return max(Decimal(0), min(d, costo)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def de_servicios(ids: list[int]) -> dict[int, dict]:
    tablas()
    if not ids:
        return {}
    return {int(x["servicio_id"]): x for x in filas(f"SELECT * FROM iw_servicio_promo WHERE servicio_id IN ({','.join(str(int(i)) for i in ids)})")}


def linea_descuento(sp: dict, costo: Decimal, periodo_ini: date, factor: Decimal = Decimal(1)):
    """(texto, monto negativo) si la promoción aplica a ese periodo; si no, None."""
    k = mes_de(sp, periodo_ini)
    if not (1 <= k <= int(sp["meses"])):
        return None
    d = (descuento(sp, costo) * factor).quantize(Decimal("0.01"), ROUND_HALF_UP)
    if d <= 0:
        return None
    return (f"Descuento promoción {sp['nombre']} (mes {k} de {sp['meses']})", -d)


def linea_prorrateo(sp: dict, costo: Decimal, inicio: date, dias: int):
    """Prorrateo de instalación a precio de promoción (regla de Julio 2026-12-03, como las empresas grandes):
    si se instala el día 1 ese recibo es el mes 1; si no, son los días de instalación y el mes 1 es el siguiente."""
    d = (descuento(sp, costo) * Decimal(dias) / Decimal(30)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    if d <= 0:
        return None
    txt = f"(mes 1 de {sp['meses']})" if inicio.day == 1 else f"(días de instalación {inicio:%d/%m})"
    return (f"Descuento promoción {sp['nombre']} {txt}", -d)


def aviso_fin(sp: dict, costo: Decimal, periodo_ini: date):
    """En el último recibo con promoción: aviso del precio normal (línea en 0)."""
    if mes_de(sp, periodo_ini) == int(sp["meses"]):
        return (f"Aviso: termina su promoción; desde el próximo recibo pagará S/ {costo:.2f}", Decimal("0.00"))
    return None


def estado(sp: dict, hoy: date | None = None) -> dict:
    hoy = hoy or date.today()
    p = _primer_mes(sp["inicio"])
    fin = _sumar_meses(p, int(sp["meses"])) - timedelta(days=1)
    k = mes_de(sp, hoy.replace(day=1))
    return {"mes": k, "termina": fin, "vigente": k <= int(sp["meses"]), "fin_permanencia": sp.get("fin_permanencia")}


def asignar(sid: int, cid: int, promo_id: int, inicio: date, op: int):
    tablas()
    pr = fila("SELECT * FROM iw_promociones WHERE id=:i", i=promo_id)
    if not pr:
        raise ValueError("Promoción no encontrada")
    fin_perm = _sumar_meses(inicio, int(pr["permanencia"])) if int(pr["permanencia"] or 0) else None
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_servicio_promo (servicio_id, idcliente, promo_id, nombre, tipo, valor, meses, inicio, permanencia, "
                       "fin_permanencia, operador) VALUES (:s, :c, :p, :n, :t, :v, :m, :i, :pe, :f, :o)"),
                  {"s": sid, "c": cid, "p": promo_id, "n": pr["nombre"], "t": pr["tipo"], "v": pr["valor"], "m": pr["meses"], "i": inicio,
                   "pe": pr["permanencia"], "f": fin_perm, "o": op})
    crud.log(cid, op, f"Promoción «{pr['nombre']}» asignada al servicio {sid}: {texto_condicion(pr)}"
             + (f", permanencia hasta {fin_perm:%d/%m/%Y}" if fin_perm else ""))


def quitar(sid: int, cid: int, op: int):
    tablas()
    x = fila("SELECT nombre FROM iw_servicio_promo WHERE servicio_id=:s", s=sid)
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_servicio_promo WHERE servicio_id=:s"), {"s": sid})
    if x:
        crud.log(cid, op, f"Promoción «{x['nombre']}» quitada del servicio {sid}")


def texto_condicion(p) -> str:
    v = Decimal(p["valor"] or 0)
    q = {"precio": f"S/ {v:.2f} al mes", "porcentaje": f"{v:.0f}% de descuento", "monto": f"S/ {v:.2f} de descuento"}.get(p["tipo"], "")
    return f"{q} los primeros {p['meses']} mes(es)"


def activas(idperfil: int = 0) -> list[dict]:
    tablas()
    return filas("SELECT * FROM iw_promociones WHERE activo=1 AND (vigente_hasta IS NULL OR vigente_hasta >= CURDATE()) "
                 "AND (idperfil=0 OR idperfil=:p OR :p=0) ORDER BY nombre", p=idperfil or 0)


# ---------------------------------------------------------------- pantallas (Servicios › Promociones)
def _grupos():
    planes = [("0", "Todos los planes")] + [(str(x["id"]), f"{x['plan']} (S/ {x['costo']})")
                                            for x in filas("SELECT id, plan, costo FROM perfiles WHERE is_disabled=0 ORDER BY plan")]
    return [("Promoción", [Campo("nombre", "Nombre", requerido=True, placeholder="Ej. Verano 3x50"),
                           Campo("idperfil", "Plan", "select", planes, ayuda="A qué plan se puede aplicar"),
                           Campo("tipo", "Tipo", "select", TIPOS),
                           Campo("valor", "Valor", "numero", requerido=True, ayuda="Precio por mes, % o S/ de descuento según el tipo"),
                           Campo("meses", "Meses de promoción", "numero", requerido=True, ayuda="Ej. 2 o 3 primeros meses"),
                           Campo("permanencia", "Contrato (plazo forzoso)", "numero", ayuda="Meses; por defecto 6 (OSIPTEL); 0 = sin permanencia"),
                           Campo("vigente_hasta", "Se puede asignar hasta", "fecha", ayuda="Vacío = sin fecha límite"),
                           Campo("descripcion", "Descripción", ayuda="Para el contrato y el vendedor"),
                           Campo("activo", "Activa", "switch")])]


def _ir(url, ok="", error=""):
    from urllib.parse import quote
    q = ("?ok=" + quote(ok)) if ok else (("?error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


@r.get("/planes/promociones")
def lista(request: Request):
    return RedirectResponse("/planes?vista=promo", status_code=303)


def _lista_vieja(request: Request):
    from .main import pagina
    tablas()
    lst = filas("SELECT p.*, COALESCE(f.plan, 'Todos') plan_txt, (SELECT COUNT(*) FROM iw_servicio_promo s WHERE s.promo_id=p.id) usos "
                "FROM iw_promociones p LEFT JOIN perfiles f ON f.id=p.idperfil ORDER BY p.activo DESC, p.id DESC")
    for x in lst:
        x["cond"] = texto_condicion(x)
        x["perm"] = f"{x['permanencia']} meses" if int(x["permanencia"] or 0) else "—"
        x["est"] = "ACTIVA" if x["activo"] else "INACTIVA"
        x["est_color"] = "#43a047" if x["activo"] else "#b6c2c9"
    return pagina(request, "lista.html", titulo="Promociones", encabezado="Planes promocionales", pk="id", filas=lst,
                  columnas=[("id", "ID", ""), ("nombre", "Nombre", "link"), ("plan_txt", "Plan", ""), ("cond", "Condición", ""),
                            ("perm", "Permanencia", ""), ("vigente_hasta", "Asignable hasta", "fecha"), ("usos", "Servicios", "badge"),
                            ("est", "Estado", "lbl")],
                  url_nuevo="/planes/promociones/nuevo", url_editar="/planes/promociones/{id}", url_eliminar="/planes/promociones/{id}/eliminar",
                  modal_tam="md",
                  nota="Precio especial por los primeros meses del servicio, con permanencia mínima opcional. Se asigna en el servicio del "
                       "cliente; el descuento sale solo en cada factura mientras dure y luego vuelve al precio normal.",
                  ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""))


@r.get("/planes/promociones/nuevo")
@r.get("/planes/promociones/{pid:int}")
def form(request: Request, pid: int = 0):
    from .main import pagina
    tablas()
    v = fila("SELECT * FROM iw_promociones WHERE id=:i", i=pid) if pid else {"activo": 1, "meses": 3, "permanencia": "6", "tipo": "precio"}
    v = dict(v or {})
    v["activo"] = "on" if v.get("activo") else ""
    return pagina(request, "form.html", titulo="Editar promoción" if pid else "Nueva promoción", grupos=_grupos(), valores=v,
                  volver="/planes/promociones", ok="", error=request.query_params.get("error", ""))


@r.post("/planes/promociones/nuevo")
@r.post("/planes/promociones/{pid:int}")
async def guardar(request: Request, pid: int = 0):
    tablas()
    try:
        d = crud.valores_form([c for _, cs in _grupos() for c in cs], await request.form())
        d["activo"] = 1 if d.get("activo") == "on" else 0
        d["vigente_hasta"] = d.get("vigente_hasta") or None
        d["permanencia"] = validar_permanencia(d.get("permanencia"))
        if int(d.get("meses") or 0) < 1:
            raise ValueError("Los meses de promoción deben ser 1 o más")
        if d["tipo"] == "porcentaje" and not (0 < Decimal(str(d["valor"])) <= 100):
            raise ValueError("El porcentaje debe estar entre 1 y 100")
        crud.guardar("iw_promociones", "id", pid, d)
    except Exception as e:  # noqa: BLE001
        return _ir(f"/planes/promociones/{pid or 'nuevo'}", error=str(e))
    return _ir("/planes?vista=promo", ok="Promoción guardada")


@r.post("/planes/promociones/{pid:int}/eliminar")
def eliminar(pid: int):
    tablas()
    if valor("SELECT COUNT(*) FROM iw_servicio_promo WHERE promo_id=:i", i=pid):
        return _ir("/planes/promociones", error="Tiene servicios asignados: desactívala en vez de eliminarla")
    crud.eliminar("iw_promociones", "id", pid)
    return _ir("/planes/promociones", ok="Promoción eliminada")


def del_plan(idperfil: int) -> dict | None:
    """La promoción de un plan promocional (los planes importados no tienen)."""
    tablas()
    return fila("SELECT * FROM iw_promociones WHERE es_plan=1 AND idperfil=:p LIMIT 1", p=int(idperfil or 0))


def al_guardar_servicio(sid: int, cid: int, idperfil: int, inicio: date, op: int):
    """Plan promocional → se asigna su promoción (si el servicio aún no la tiene). Si el servicio pasa a otro plan,
    se quita la promoción que venía del plan anterior."""
    tablas()
    pr = del_plan(idperfil)
    actual = de_servicios([sid]).get(sid)
    if pr and not (actual and int(actual["promo_id"]) == int(pr["id"])):
        asignar(sid, cid, int(pr["id"]), inicio, op)
    elif not pr and actual and fila("SELECT es_plan FROM iw_promociones WHERE id=:i", i=actual["promo_id"]) and \
            int(fila("SELECT es_plan FROM iw_promociones WHERE id=:i", i=actual["promo_id"])["es_plan"] or 0):
        quitar(sid, cid, op)
