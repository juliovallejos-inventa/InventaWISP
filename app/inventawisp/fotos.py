"""ERP › Fotos y actas de los trabajos de campo (Julio, 07/12).

El técnico sube desde el celular (cámara o galería) fotos de actas, contrato, DNI, equipo, antes/después… en cualquier
trabajo: instalaciones (ventas ERP) y órdenes de trabajo (averías, mantenimientos, planta externa e interna, otros).

Optimización: el navegador ya las achica antes de subir (ahorra datos móviles) y el servidor las vuelve a procesar con
Pillow: gira según EXIF, máximo 1600 px de lado, JPEG calidad 80 progresivo y SIN metadatos (EXIF/GPS del celular).
Se guardan en /archivos/erp/fotos/<tipo>/<id>/ (volumen persistente de la VM).
"""
import io
import os
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy import text

from . import ventas_campo as vc
from .db import valor, engine, fila, filas, una_vez

r = APIRouter()
BASE = "/erp/fotos"
CARPETA = "/archivos/erp/fotos"
LADO = 1600
CALIDAD = 80
MAX_BYTES = 20 * 1024 * 1024
MAX_POR_VEZ = 15
TIPOS = ("venta", "orden")
CATEGORIAS = {"acta": "Acta", "contrato": "Contrato", "dni": "DNI", "equipo": "Equipo / ONU", "antes": "Antes", "despues": "Después",
              "trabajo": "Trabajo", "otro": "Otro"}


@una_vez
def tablas():
    with engine.begin() as c:
        c.execute(text(
            "CREATE TABLE IF NOT EXISTS iw_erp_fotos (id INT AUTO_INCREMENT PRIMARY KEY, tipo VARCHAR(10) NOT NULL, ref_id INT NOT NULL, "
            "categoria VARCHAR(12) NOT NULL DEFAULT 'otro', archivo VARCHAR(200) NOT NULL, bytes INT NOT NULL DEFAULT 0, "
            "ancho INT NOT NULL DEFAULT 0, alto INT NOT NULL DEFAULT 0, nota VARCHAR(250) NOT NULL DEFAULT '', subido_por INT NOT NULL DEFAULT 0, "
            "creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY k_ref (tipo, ref_id)) DEFAULT CHARSET=utf8mb4"))


def _estampar(im, lineas: list[str]):
    """Leyenda abajo de la foto (Julio 18/12): fecha y hora, GPS, cliente, técnico y trabajo, sobre una franja oscura."""
    from PIL import Image, ImageDraw, ImageFont
    lineas = [x for x in lineas if x]
    if not lineas:
        return im
    t = max(14, round(min(im.width, im.height) * 0.024))
    try:
        fb = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", t)
        fn = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", t)
    except Exception:  # noqa: BLE001
        fb = fn = ImageFont.load_default()
    pad, alto_l = round(t * 0.6), round(t * 1.32)
    # cortar las líneas largas para que entren en el ancho
    d0 = ImageDraw.Draw(im)
    out = []
    for i, x in enumerate(lineas):
        f = fb if i == 0 else fn
        while d0.textlength(x, font=f) > im.width - 2 * pad and len(x) > 8:
            x = x[:-2]
            if not x.endswith("…"):
                x = x[:-1] + "…"
        out.append((x, f))
    h = pad * 2 + alto_l * len(out)
    capa = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(capa)
    d.rectangle([0, im.height - h, im.width, im.height], fill=(0, 0, 0, 150))
    y = im.height - h + pad
    for x, f in out:
        d.text((pad + 1, y + 1), x, font=f, fill=(0, 0, 0, 200))
        d.text((pad, y), x, font=f, fill=(255, 255, 255, 255))
        y += alto_l
    im = Image.alpha_composite(im.convert("RGBA"), capa)
    # logo pequeño arriba a la izquierda, sobre una placa blanca (Julio 18/12)
    lg = _logo()
    if lg is not None:
        ancho = max(80, round(im.width * 0.18))
        lg = lg.copy()
        lg.thumbnail((ancho, ancho), Image.LANCZOS)
        m = round(t * 0.6)
        placa = Image.new("RGBA", (lg.width + 2 * m, lg.height + 2 * m), (0, 0, 0, 0))
        ImageDraw.Draw(placa).rounded_rectangle([0, 0, placa.width - 1, placa.height - 1], radius=m, fill=(255, 255, 255, 215))
        placa.alpha_composite(lg, (m, m))
        im.alpha_composite(placa, (m, m))
    return im.convert("RGB")


_LOGO = {}


def _logo():
    """Logo de la empresa (Ajustes › General), en caché 10 min."""
    import time
    from PIL import Image
    if _LOGO and time.time() - _LOGO["t"] < 600:
        return _LOGO["im"]
    im = None
    for ruta in ("/archivos/logos/factura.png", "/archivos/logos/principal.png",
                 os.path.join(os.path.dirname(__file__), "static", "images", "logofactura.png")):
        if os.path.isfile(ruta):
            try:
                im = Image.open(ruta).convert("RGBA")
                bb = im.getbbox()
                im = im.crop(bb) if bb else im
                break
            except Exception:  # noqa: BLE001
                im = None
    _LOGO.update(t=time.time(), im=im)
    return im


def leyenda(request, tipo: str, ref: int, gps: str = "", prec: str = "") -> list[str]:
    """Texto de la leyenda de una foto de campo."""
    from . import ordenes
    ahora = datetime.now()
    cli, tec, trabajo, gps_ref = "", "", "", ""
    if tipo == "orden":
        o = fila(ordenes.SELECT + "WHERE o.id=:i", i=ref) or {}
        cli = (o.get("nombre") or "") + (f" (Nº {o['cliente_id']})" if o.get("cliente_id") else "")
        tec = o.get("ntecnico") or ""
        trabajo = (ordenes.titulo_de(o) if o.get("codigo") else f"Orden Nº {ref} · {ordenes.TIPOS.get(o.get('tipo'), o.get('tipo') or '')}")
        gps_ref = o.get("coordenadas") or ""
    else:
        v = vc._venta(ref) or {}
        cli = (v.get("nombre") or "") + (f" (Nº {v['cliente_id']})" if v.get("cliente_id") else "")
        tec = v.get("ntecnico") or ""
        trabajo = f"Instalación Nº {ref}"
        gps_ref = v.get("coordenadas") or ""
    quien = (request.state.op or {}).get("nombre") or ""
    if gps:
        g = f"GPS: {gps}" + (f" (±{prec} m)" if prec else "")
    elif gps_ref:
        g = f"GPS del trabajo: {gps_ref} (sin ubicación del celular)"
    else:
        g = "GPS: sin ubicación"
    return [f"{ahora:%d/%m/%Y %H:%M:%S} · {trabajo}", g, f"Cliente: {cli}" if cli else "",
            f"Técnico: {tec or quien}" + (f" · subió: {quien}" if tec and quien and quien != tec else "")]


def optimizar(datos: bytes, lineas: list[str] | None = None) -> tuple[bytes, int, int]:
    """JPEG liviano y sin metadatos (con leyenda si se pasa). ValueError si no es una imagen."""
    from PIL import Image, ImageOps
    try:
        im = Image.open(io.BytesIO(datos))
        im.load()
    except Exception:
        raise ValueError("Uno de los archivos no es una imagen (usa JPG, PNG o WEBP)") from None
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        fondo = Image.new("RGB", im.size, (255, 255, 255))
        fondo.paste(im, mask=im.split()[-1])
        im = fondo
    elif im.mode != "RGB":
        im = im.convert("RGB")
    im.thumbnail((LADO, LADO), Image.LANCZOS)
    if lineas:
        im = _estampar(im, lineas)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=CALIDAD, optimize=True, progressive=True)
    return out.getvalue(), im.width, im.height


# ---------------------------------------------------------------- quién puede
def _orden_ok(request, oid: int, subir: bool) -> bool:
    from . import acceso, ordenes
    o = fila("SELECT tecnico_id, tipo, jefe_planta_id, estado, cerrado FROM iw_erp_ordenes WHERE id=:i", i=oid)
    if not o:
        return False
    if acceso.es_libre(request.state.op) or vc._puede(request, "admin") or vc._puede(request, "ordenes"):
        return True
    coord, jefe, me = ordenes._quien(request)
    if jefe and o["tipo"] in ordenes.DE_PLANTA:
        return True
    if not (bool(me) and int(o["tecnico_id"] or 0) == int(me["id"])):
        return False
    if subir and o["tipo"] in ordenes.DE_PLANTA and o["estado"] in ("pendiente", "asignada"):  # Julio 18/12: primero Iniciar
        return False
    if subir and o["estado"] in ("cerrada", "anulada"):  # el técnico sube fotos de lo cerrado solo el mismo día (Julio 07/12)
        from datetime import date as _d
        return bool(o["cerrado"]) and o["cerrado"].date() == _d.today()
    return True


def _venta_ok(request, vid: int, subir: bool) -> bool:
    from . import tecnico
    v = vc._venta(vid)
    if not v:
        return False
    if tecnico._es_mia(request, v) or vc._puede(request, "validar") or vc._puede(request, "admin"):
        return True
    return (not subir) and vc._puede_ver(request, v)


def permitido(request, tipo: str, ref: int, subir: bool = False) -> bool:
    if tipo == "orden":
        return _orden_ok(request, ref, subir)
    if tipo == "venta":
        return _venta_ok(request, ref, subir)
    return False


# ---------------------------------------------------------------- para las pantallas
def de(tipo: str, ids) -> dict[int, list[dict]]:
    """{ref_id: [fotos]} de varios trabajos a la vez."""
    ids = [int(i) for i in ids if i]
    if not ids:
        return {}
    tablas()
    res: dict[int, list[dict]] = {}
    for f in filas(f"SELECT f.*, l.nombre nsubio FROM iw_erp_fotos f LEFT JOIN login l ON l.id=f.subido_por "
                   f"WHERE f.tipo=:t AND f.ref_id IN ({','.join(map(str, ids))}) ORDER BY f.id", t=tipo):
        f = dict(f)
        f["cat_txt"] = CATEGORIAS.get(f["categoria"], f["categoria"])
        res.setdefault(int(f["ref_id"]), []).append(f)
    return res


def _volver(form, tipo, ref):
    v = str(form.get("volver") or "")
    return v if v.startswith("/erp/") and "//" not in v else ("/erp/tecnico" if tipo == "orden" else f"/erp/tecnico/{ref}")


@r.post(BASE + "/{tipo}/{ref:int}/subir")
async def subir(request: Request, tipo: str, ref: int):
    tablas()
    form = await request.form()
    volver = _volver(form, tipo, ref)
    n = 0

    def fin(ok="", error=""):
        # la pantalla envía las fotos por tandas (límite del proxy, Julio 28/12) y pide la respuesta en JSON
        if request.headers.get("x-fotos-json"):
            return JSONResponse({"ok": not error, "error": error, "n": n, "volver": volver})
        return vc._ir(volver, ok=ok, error=error)
    if tipo not in TIPOS or not permitido(request, tipo, ref, subir=True):
        return fin(error="No puedes subir fotos a ese trabajo")
    cat = str(form.get("categoria") or "otro")
    cat = cat if cat in CATEGORIAS else "otro"
    nota = " ".join(str(form.get("nota") or "").split())[:250]
    archivos = [f for f in form.getlist("fotos") if getattr(f, "filename", "")]
    if not archivos:
        return fin(error="Elige o toma al menos una foto")
    if len(archivos) > MAX_POR_VEZ:
        return fin(error=f"Sube hasta {MAX_POR_VEZ} fotos a la vez")
    carpeta = os.path.join(CARPETA, tipo, str(ref))
    os.makedirs(carpeta, exist_ok=True)
    antes, despues = 0, 0
    import re as _re
    gps = str(form.get("gps") or "").strip()
    gps = gps if _re.fullmatch(r"-?\d{1,2}\.\d{3,8},-?\d{1,3}\.\d{3,8}", gps) else ""
    prec = str(form.get("prec") or "")
    lineas = leyenda(request, tipo, ref, gps, prec if prec.isdigit() else "")
    try:
        for up in archivos:
            datos = await up.read()
            if len(datos) > MAX_BYTES:
                raise ValueError("Una foto supera 20 MB")
            jpg, w, h = optimizar(datos, lineas)
            nombre = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}.jpg"
            with open(os.path.join(carpeta, nombre), "wb") as fh:
                fh.write(jpg)
            with engine.begin() as c:
                c.execute(text("INSERT INTO iw_erp_fotos (tipo, ref_id, categoria, archivo, bytes, ancho, alto, nota, subido_por) "
                               "VALUES (:t, :r, :c, :a, :b, :w, :h, :n, :o)"),
                          {"t": tipo, "r": ref, "c": cat, "a": f"{tipo}/{ref}/{nombre}", "b": len(jpg), "w": w, "h": h, "n": nota,
                           "o": vc._op(request)})
            n += 1
            antes += len(datos)
            despues += len(jpg)
    except ValueError as e:
        return fin(error=(f"Se subieron {n}. " if n and not request.headers.get("x-fotos-json") else "") + str(e))
    from . import crud
    cid = 0
    if tipo == "orden":
        cid = int((fila("SELECT cliente_id FROM iw_erp_ordenes WHERE id=:i", i=ref) or {}).get("cliente_id") or 0)
    else:
        v = vc._venta(ref) or {}
        cid = int(v.get("cliente_id") or 0)
        with engine.begin() as c:
            vc._log(c, ref, vc._op(request), v.get("estado") or "", f"{n} foto(s) subida(s): {CATEGORIAS[cat]}" + (f" · {nota}" if nota else ""))
    crud.log(cid, vc._op(request), f"ERP: {n} foto(s) ({CATEGORIAS[cat]}) en {'orden de trabajo' if tipo == 'orden' else 'instalación'} Nº {ref}")
    kb = lambda b: f"{b / 1024 / 1024:.1f} MB" if b >= 1024 * 1024 else f"{b // 1024} KB"  # noqa: E731
    return fin(ok=f"{n} foto(s) guardada(s) ({kb(despues)}" + (f", antes {kb(antes)}" if antes > despues * 1.2 else "") + ")")


@una_vez
def _tabla_notas():
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_erp_notas (id INT AUTO_INCREMENT PRIMARY KEY, tipo VARCHAR(10) NOT NULL, ref_id INT NOT NULL, "
                       "texto VARCHAR(250) NOT NULL, op INT NOT NULL DEFAULT 0, creado DATETIME DEFAULT CURRENT_TIMESTAMP, KEY r (tipo, ref_id))"))


def notas_de(tipo: str, ref) -> list[dict]:
    """Notas guardadas con «Guardar nota» (se muestran en la tarjeta del trabajo)."""
    try:
        _tabla_notas()
        return filas("SELECT n.texto, n.creado, l.nombre FROM iw_erp_notas n LEFT JOIN login l ON l.id=n.op WHERE n.tipo=:t AND n.ref_id=:r ORDER BY n.id",
                     t=tipo, r=int(ref or 0))
    except Exception:  # noqa: BLE001
        return []


@r.post(BASE + "/{tipo}/{ref:int}/nota")
async def nota(request: Request, tipo: str, ref: int):
    """Julio 19/12: guardar una nota adicional del trabajo sin tener que subir fotos."""
    form = await request.form()
    volver = _volver(form, tipo, ref)
    if tipo not in TIPOS or not permitido(request, tipo, ref, subir=True):
        return vc._ir(volver, error="No puedes agregar notas a ese trabajo")
    txt = " ".join(str(form.get("nota") or "").split())[:250]
    if not txt:
        return vc._ir(volver, error="Escribe la nota")
    from . import crud
    _tabla_notas()
    quien = valor("SELECT nombre FROM login WHERE id=:i", i=vc._op(request)) or ""
    linea = f"[{datetime.now():%d/%m %H:%M}] Nota de {quien}: {txt}"
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_erp_notas (tipo, ref_id, texto, op) VALUES (:t,:r,:x,:o)"), {"t": tipo, "r": ref, "x": txt, "o": vc._op(request)})
        if tipo == "orden":
            c.execute(text("UPDATE iw_erp_ordenes SET detalle=CONCAT(COALESCE(detalle,''), :l) WHERE id=:i"), {"l": "\n" + linea, "i": ref})
            cid = int(valor("SELECT cliente_id FROM iw_erp_ordenes WHERE id=:i", i=ref) or 0)
        else:
            vc._log(c, ref, vc._op(request), "", "Nota: " + txt)  # estado vacío: nota silenciosa, sin aviso a Telegram
            cid = int((vc._venta(ref) or {}).get("cliente_id") or 0)
    crud.log(cid, vc._op(request), f"ERP: nota en {'orden de trabajo' if tipo == 'orden' else 'instalación'} Nº {ref}: {txt}")
    return vc._ir(volver, ok="Nota guardada")


@r.get(BASE + "/{fid:int}")
def ver(request: Request, fid: int, descargar: int = 0):
    tablas()
    f = fila("SELECT * FROM iw_erp_fotos WHERE id=:i", i=fid)
    from . import trabajos_alm
    if not f or not (permitido(request, f["tipo"], int(f["ref_id"])) or trabajos_alm.puede(request)):
        return HTMLResponse("No encontrada", status_code=404)
    base = os.path.realpath(CARPETA)
    p = os.path.realpath(os.path.join(base, f["archivo"]))
    if not p.startswith(base + os.sep) or not os.path.isfile(p):
        return HTMLResponse("No encontrada", status_code=404)
    if descargar:  # botón Descargar del visor
        import re as _re
        nom = _re.sub(r"[^A-Za-z0-9_-]+", "_", f"{f['tipo']}_{f['ref_id']}_{f.get('categoria') or 'foto'}_{fid}") + ".jpg"
        return FileResponse(p, media_type="image/jpeg", filename=nom, headers={"Cache-Control": "private, max-age=86400"})
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


def puede_editar(request) -> bool:
    """Recortar y girar fotos ya subidas: coordinación / administración (Julio, 18/12)."""
    from . import acceso
    op = getattr(request.state, "op", None)
    return bool(op) and (acceso.es_libre(op) or vc._puede(request, "admin") or vc._puede(request, "ordenes") or vc._puede(request, "asignar"))


@r.post(BASE + "/{fid:int}/editar")
async def editar(request: Request, fid: int):
    """Reemplaza la foto por la versión recortada/girada en el visor. El original queda como respaldo (.orig.jpg)."""
    from . import crud
    tablas()
    f = fila("SELECT * FROM iw_erp_fotos WHERE id=:i", i=fid)
    if not f or not permitido(request, f["tipo"], int(f["ref_id"])):
        return JSONResponse({"ok": False, "error": "La foto no existe"})
    if not puede_editar(request):
        return JSONResponse({"ok": False, "error": "Solo coordinación puede editar las fotos"})
    form = await request.form()
    up = form.get("imagen")
    datos = await up.read() if up is not None and hasattr(up, "read") else b""
    if not datos or len(datos) > MAX_BYTES:
        return JSONResponse({"ok": False, "error": "No llegó la imagen editada"})
    try:
        jpg, w, h = optimizar(datos)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "La imagen editada no es válida"})
    base = os.path.realpath(CARPETA)
    p = os.path.realpath(os.path.join(base, f["archivo"]))
    if not p.startswith(base + os.sep) or not os.path.isfile(p):
        return JSONResponse({"ok": False, "error": "No encuentro el archivo de la foto"})
    orig = p[:-4] + ".orig.jpg"
    if not os.path.exists(orig):
        os.replace(p, orig)
    with open(p + ".tmp", "wb") as fh:
        fh.write(jpg)
    os.replace(p + ".tmp", p)
    with engine.begin() as c:
        c.execute(text("UPDATE iw_erp_fotos SET bytes=:b, ancho=:w, alto=:h WHERE id=:i"), {"b": len(jpg), "w": w, "h": h, "i": fid})
    cid = 0
    if f["tipo"] == "orden":
        cid = int((fila("SELECT cliente_id FROM iw_erp_ordenes WHERE id=:i", i=f["ref_id"]) or {}).get("cliente_id") or 0)
    else:
        cid = int((vc._venta(int(f["ref_id"])) or {}).get("cliente_id") or 0)
        with engine.begin() as c:
            vc._log(c, int(f["ref_id"]), vc._op(request), "", f"Foto {CATEGORIAS.get(f['categoria'], 'foto')} recortada/girada por coordinación")
    crud.log(cid, vc._op(request), f"ERP: foto Nº {fid} editada (recorte/giro)")
    return JSONResponse({"ok": True, "v": len(jpg)})


@r.post(BASE + "/{fid:int}/eliminar")
async def eliminar(request: Request, fid: int):
    """La borra quien la subió (hasta 24 h después) o coordinación / administración."""
    tablas()
    from . import acceso
    form = await request.form()
    f = fila("SELECT * FROM iw_erp_fotos WHERE id=:i", i=fid)
    volver = _volver(form, (f or {}).get("tipo", "orden"), (f or {}).get("ref_id", 0))
    if not f:
        return vc._ir(volver, error="La foto no existe")
    jefe = acceso.es_libre(request.state.op) or vc._puede(request, "admin") or vc._puede(request, "ordenes")
    propia = int(f["subido_por"]) == vc._op(request) and f["creado"] and f["creado"] > datetime.now() - timedelta(hours=24)
    if not (jefe or propia) or not permitido(request, f["tipo"], int(f["ref_id"])):
        return vc._ir(volver, error="Solo quien la subió (dentro de 24 h) o coordinación puede borrarla")
    with engine.begin() as c:
        c.execute(text("DELETE FROM iw_erp_fotos WHERE id=:i"), {"i": fid})
    base = os.path.realpath(CARPETA)
    p = os.path.realpath(os.path.join(base, f["archivo"]))
    if p.startswith(base + os.sep) and os.path.isfile(p):
        os.remove(p)
    return vc._ir(volver, ok="Foto eliminada")
