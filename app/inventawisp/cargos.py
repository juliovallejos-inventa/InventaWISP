"""Montos de Mora y Reconexión por cliente (pedido de Julio 2026-12-02).

En la plantilla de configuración, junto a los check «Aplicar Mora» y «Aplicar Reconexión», va un monto (por defecto 0).
Al crear el cliente desde la plantilla se guardan sus montos aquí. Si el cliente no tiene registro (clientes antiguos),
se usan los montos de la plantilla predeterminada (la primera).
"""
from decimal import Decimal

from sqlalchemy import text

from .db import engine, fila

_OK = False


def tabla():
    global _OK
    if not _OK:
        with engine.begin() as c:
            c.execute(text("CREATE TABLE IF NOT EXISTS iw_cliente_cargos (cliente INT PRIMARY KEY, monto_mora DECIMAL(10,2) NOT NULL DEFAULT 0, "
                           "monto_reconexion DECIMAL(10,2) NOT NULL DEFAULT 0)"))
        _OK = True


def _num(v) -> Decimal:
    try:
        return max(Decimal(str(v or "0").replace(",", ".")), Decimal("0"))
    except Exception:  # noqa: BLE001
        return Decimal("0")


def guardar(cid: int, mora, reconexion):
    tabla()
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_cliente_cargos (cliente, monto_mora, monto_reconexion) VALUES (:c, :m, :r)"),
                  {"c": cid, "m": _num(mora), "r": _num(reconexion)})


_DEF = {}


def predeterminados() -> dict:
    if "v" not in _DEF:
        from . import phpser
        x = fila("SELECT data FROM predeterminado ORDER BY id LIMIT 1")
        cfg = (phpser.loads(x["data"]).get("config") or {}) if x else {}
        _DEF["v"] = {"mora": _num(cfg.get("monto_mora")), "reconexion": _num(cfg.get("monto_reconexion"))}
    return _DEF["v"]


def limpiar_cache():
    _DEF.clear()


def montos(cid: int) -> dict:
    tabla()
    x = fila("SELECT monto_mora, monto_reconexion FROM iw_cliente_cargos WHERE cliente=:c", c=cid)
    if x:
        return {"mora": Decimal(x["monto_mora"] or 0), "reconexion": Decimal(x["monto_reconexion"] or 0)}
    return predeterminados()
