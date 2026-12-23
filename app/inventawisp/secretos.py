"""Contraseñas y tokens guardados que se pueden ver con el ojito (Julio 23/12).

La clave nunca viaja dentro de la página: el campo solo lleva su código en data-secreto («cfg:correo_pass», «router:4»…) y
base.js la pide aquí al pulsar el ojo. Solo la recibe el administrador y cada vista queda en el log (sin el valor).

Para un campo nuevo: agregar su código en _leer y poner data-secreto en el input (en form.html basta con pasar secretos={campo: código}).
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import crud
from .db import fila, valor

r = APIRouter()

# iw_ajustes que se pueden ver: clave -> nombre para el log
AJUSTES = {"wa_token": "token de Chatwoot (WhatsApp)", "tgc_token": "token del bot de Telegram (clientes)", "inventaolt_key": "API key de InventaOLT",
           "sunat_token": "token de Nubefact"}
# tblconfiguration fuera de las páginas de Ajustes
CONFIG = {"iw_erp_tgv_token": "token del bot de alertas de ventas", "iw_erp_tg_token": "token del bot del grupo de técnicos"}


def _nombre(tabla: str, col: str, ident: int) -> str:
    return str(valor(f"SELECT {col} FROM {tabla} WHERE id=:i", i=ident) or ident)


def _leer(codigo: str) -> tuple[str, str]:
    """(nombre para el log, valor guardado). LookupError si el código no es de un campo que se pueda ver."""
    from . import ajustes, mikrotik
    tipo, _, resto = codigo.partition(":")
    if tipo == "cfg":
        campos = {c.nombre: f"{c.etiqueta} ({p[0]})" for p in ajustes.PAGINAS.values() for _, cs in p[2] for c in cs if c.tipo == "clave"}
        if resto in campos:
            if resto.startswith(ajustes.PROPIOS):
                return campos[resto], valor("SELECT valor FROM iw_ajustes WHERE clave=:k", k=resto) or ""
            return campos[resto], crud.ajustes_leer([resto])[resto] or ""
        if resto in CONFIG:
            return CONFIG[resto], crud.ajustes_leer([resto])[resto] or ""
    elif tipo == "aj" and resto in AJUSTES:
        return AJUSTES[resto], valor("SELECT valor FROM iw_ajustes WHERE clave=:k", k=resto) or ""
    elif codigo == "sms:3":
        return "token del Gateway Genérico (SMS)", valor("SELECT contrasenaapi FROM smsconfig WHERE id=3") or ""
    ident, _, campo = resto.partition(":")
    if ident.isdigit():
        i = int(ident)
        if tipo == "cloud":
            x = fila("SELECT * FROM cloud WHERE id=:i", i=i) or {}
            titulo, _, campos_n, _ = ajustes.NUBES.get(x.get("tipo"), ("", "", [], []))
            et = next((c[1] for c in campos_n if c[0] == campo and c[2] == "clave"), "")
            if et:
                return f"{et} de {titulo}", x.get(campo) or ""
        elif tipo == "pasarela" and campo == "pin":
            return f"llave privada de la pasarela {_nombre('pasarela', 'tipo', i)}", valor("SELECT pin FROM pasarela WHERE id=:i", i=i) or ""
        elif tipo == "emisor" and campo == "password":
            return f"contraseña del equipo {_nombre('emisores', 'nombre', i)}", valor("SELECT password FROM emisores WHERE id=:i", i=i) or ""
        elif tipo == "router" and not campo:
            return f"contraseña API del router {_nombre('server', 'nodo', i)}", (mikrotik.credenciales(i) or {}).get("clave", "")
        elif tipo == "respaldo" and not campo:
            return f"contraseña del router de respaldo {_nombre('iw_routers_respaldo', 'nombre', i)}", mikrotik.clave_respaldo(i)
        elif tipo == "radius" and campo:  # el secret vive en el MikroTik, no en la base
            api = mikrotik.conectar(i)
            try:
                x = next((x for x in api.leer("/radius/print") if x.get(".id") == campo), {})
            finally:
                api.cerrar()
            return f"secret RADIUS del router {_nombre('server', 'nodo', i)}", x.get("secret") or ""
    raise LookupError("Este campo no se puede mostrar")


@r.post("/secreto")
async def ver(request: Request):
    from starlette.concurrency import run_in_threadpool

    from . import acceso
    if not acceso.es_libre(request.state.op):
        return JSONResponse({"error": "Solo el administrador puede ver la contraseña guardada"}, status_code=403)
    codigo = str((await request.form()).get("codigo") or "")
    try:
        nombre, v = await run_in_threadpool(_leer, codigo)
    except LookupError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"No se pudo leer la contraseña guardada ({type(e).__name__})"}, status_code=502)
    if not v:
        return JSONResponse({"error": "No hay contraseña guardada en este campo o no se puede leer"}, status_code=404)
    crud.log(0, int(request.state.op["id"]), f"Vio con el ojo: {nombre}")
    return JSONResponse({"clave": v}, headers={"Cache-Control": "no-store"})
