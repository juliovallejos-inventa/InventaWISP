"""Equivalencias de vendedor: el campo «Vendedor» del cliente a veces tiene el DNI y a veces el nombre escrito a mano
(«tatiana asenjo», «Anyela Castillo», «JESSICA GUANILO»…). Aquí se dice a qué persona de ERP › Personal corresponde cada
texto, para que el KPI de clientes y el Reporte de ventas sumen bien. No se modifica ningún cliente.

- Las equivalencias seguras (todas las palabras del texto coinciden con UNA sola persona) se crean solas (auto=1).
- Las dudosas («Karen», «LAURA», «Jorge») se eligen a mano en ERP › Equivalencias de vendedor.
"""
import re
import unicodedata
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from .db import engine, filas

r = APIRouter()
_LISTO = False
_CACHE: dict = {}


def _norm_texto(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def _palabras(s: str) -> list[str]:
    s = unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode().upper()
    return re.sub(r"[^A-Z ]", " ", s).split()


def tablas():
    global _LISTO
    if _LISTO:
        return
    with engine.begin() as c:
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_crm_vendedor_alias (texto VARCHAR(120) PRIMARY KEY, personal_id INT NULL, "
                       "auto TINYINT NOT NULL DEFAULT 0, por VARCHAR(60) NOT NULL DEFAULT '', creado DATETIME DEFAULT CURRENT_TIMESTAMP)"))
        c.execute(text("CREATE TABLE IF NOT EXISTS iw_crm_vendedor_cambios (id INT AUTO_INCREMENT PRIMARY KEY, cliente_id INT NOT NULL, antes VARCHAR(120), "
                       "despues VARCHAR(30), fecha DATETIME DEFAULT CURRENT_TIMESTAMP, operador INT NOT NULL DEFAULT 0, KEY k_c (cliente_id))"))
    _LISTO = True


def pasar_a_dni(c, k: str, pid: int, op: int) -> int:
    """Reemplaza en la ficha de los clientes el vendedor escrito a mano (texto normalizado k) por el DNI de la persona asignada.
    Cada cambio queda en iw_crm_vendedor_cambios (valor anterior) para poder deshacerlo."""
    dni = c.execute(text("SELECT TRIM(dni) FROM iw_crm_personal WHERE id=:p"), {"p": pid}).scalar()
    if not dni:
        return 0
    ids = [(int(x["id"]), x["v"]) for x in c.execute(text("SELECT id, Vendedor v FROM usuarios WHERE TRIM(COALESCE(Vendedor,''))<>''")).mappings()
           if _norm_texto(x["v"]) == k and x["v"].strip() != dni]
    for cid, antes in ids:
        c.execute(text("INSERT INTO iw_crm_vendedor_cambios (cliente_id, antes, despues, operador) VALUES (:c,:a,:d,:o)"),
                  {"c": cid, "a": antes[:120], "d": dni, "o": op})
        c.execute(text("UPDATE usuarios SET Vendedor=:d WHERE id=:c"), {"d": dni, "c": cid})
    return len(ids)


def _candidatos(texto: str, pers: list[dict]) -> list[dict]:
    t = _palabras(texto)
    if not t:
        return []
    return [p for p in pers if all(any(w == q or (len(w) >= 4 and q.startswith(w)) for q in _palabras(p["nombre"])) for w in t)]


def auto_completar() -> int:
    """Crea las equivalencias seguras: texto de 2 o más palabras que coincide con una sola persona."""
    tablas()
    pers = filas("SELECT id, dni, nombre FROM iw_crm_personal")
    dnis = {(p["dni"] or "").strip() for p in pers}
    hechas = {x["texto"] for x in filas("SELECT texto FROM iw_crm_vendedor_alias")}
    n = 0
    with engine.begin() as c:
        for x in filas("SELECT TRIM(Vendedor) v FROM usuarios WHERE TRIM(COALESCE(Vendedor,''))<>'' GROUP BY TRIM(Vendedor)"):
            v = x["v"]
            k = _norm_texto(v)
            if v in dnis or k in hechas or len(_palabras(v)) < 2:
                continue
            cand = _candidatos(v, pers)
            if len(cand) == 1:
                c.execute(text("INSERT IGNORE INTO iw_crm_vendedor_alias (texto, personal_id, auto, por) VALUES (:t, :p, 1, 'automático')"),
                          {"t": k[:120], "p": cand[0]["id"]})
                hechas.add(k)
                n += 1
    _CACHE.clear()
    return n


def mapa() -> dict:
    """{texto normalizado: dni de la persona} para resolver el vendedor escrito a mano."""
    if "m" not in _CACHE:
        tablas()
        _CACHE["m"] = {x["texto"]: (x["dni"] or "").strip() for x in filas(
            "SELECT a.texto, p.dni FROM iw_crm_vendedor_alias a JOIN iw_crm_personal p ON p.id=a.personal_id WHERE a.personal_id IS NOT NULL")}
    return _CACHE["m"]


def resolver(valor: str, m: dict | None = None) -> str:
    """DNI del vendedor (si el texto es un nombre con equivalencia) o el mismo texto."""
    v = (valor or "").strip()
    m = mapa() if m is None else m
    return m.get(_norm_texto(v), v)


# ---------------------------------------------------------------- pantalla
def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


@r.get("/erp/vendedores")
def pantalla(request: Request, ver: str = "pendientes", orden: str = "reciente"):
    tablas()
    pers = filas("SELECT p.id, p.dni, p.nombre, p.activo, p.rol, j.nombre jefe FROM iw_crm_personal p LEFT JOIN iw_crm_personal j ON j.id=p.jefe_id "
                 "ORDER BY p.activo DESC, p.nombre")
    dnis = {(p["dni"] or "").strip() for p in pers}
    alias = {x["texto"]: x for x in filas("SELECT a.*, p.nombre persona FROM iw_crm_vendedor_alias a LEFT JOIN iw_crm_personal p ON p.id=a.personal_id")}
    filas_ = []
    for x in filas("SELECT TRIM(u.Vendedor) v, COUNT(*) n, SUM(u.estado='ACTIVO') act, MIN(s.inst) desde, MAX(s.inst) hasta FROM usuarios u "
                   "LEFT JOIN (SELECT idcliente, MIN(NULLIF(instalado,'0000-00-00')) inst FROM tblservicios GROUP BY idcliente) s ON s.idcliente=u.id "
                   "WHERE TRIM(COALESCE(u.Vendedor,''))<>'' GROUP BY TRIM(u.Vendedor) ORDER BY n DESC"):
        if x["v"] in dnis:
            continue
        a = alias.get(_norm_texto(x["v"]))
        if ver == "pendientes" and a and a["personal_id"]:
            continue
        if ver == "pendientes" and a and a["personal_id"] is None and a["por"] == "ignorar":
            continue
        filas_.append({"texto": x["v"], "n": x["n"], "act": int(x["act"] or 0), "desde": x["desde"], "hasta": x["hasta"],
                       "anio": x["hasta"].year if x["hasta"] else 0, "a": a, "sugeridos": [p["id"] for p in _candidatos(x["v"], pers)]})
    claves = {"reciente": lambda f: (-f["anio"], -(f["hasta"].toordinal() if f["hasta"] else 0), -f["n"]),
              "antiguo": lambda f: (f["anio"] or 9999, f["hasta"].toordinal() if f["hasta"] else 0),
              "clientes": lambda f: -f["n"], "activos": lambda f: (-f["act"], -f["n"])}
    filas_.sort(key=claves.get(orden, claves["reciente"]))
    resueltos = sum(1 for a in alias.values() if a["personal_id"])
    por_pasar = sum(int(x["n"]) for x in filas("SELECT TRIM(Vendedor) v, COUNT(*) n FROM usuarios WHERE TRIM(COALESCE(Vendedor,''))<>'' GROUP BY TRIM(Vendedor)")
                    if x["v"] not in dnis and (alias.get(_norm_texto(x["v"])) or {}).get("personal_id"))
    return _pagina(request, "erp_vendedores.html", filas=filas_, pers=pers, ver=ver, resueltos=resueltos, por_pasar=por_pasar, orden=orden)


@r.post("/erp/vendedores")
async def guardar(request: Request):
    from . import crud
    tablas()
    f = await request.form()
    texto = (f.get("texto") or "").strip()
    pid = (f.get("personal_id") or "").strip()
    if not texto:
        return RedirectResponse("/erp/vendedores?error=" + quote("Falta el texto"), status_code=303)
    k = _norm_texto(texto)[:120]
    usuario = request.state.op.get("usuario", "")
    with engine.begin() as c:
        if pid == "ignorar":
            c.execute(text("REPLACE INTO iw_crm_vendedor_alias (texto, personal_id, auto, por) VALUES (:t, NULL, 0, 'ignorar')"), {"t": k})
        elif pid:
            c.execute(text("REPLACE INTO iw_crm_vendedor_alias (texto, personal_id, auto, por) VALUES (:t, :p, 0, :u)"), {"t": k, "p": int(pid), "u": usuario})
            pasados = pasar_a_dni(c, k, int(pid), int(request.state.op["id"]))
        else:
            c.execute(text("DELETE FROM iw_crm_vendedor_alias WHERE texto=:t"), {"t": k})
    _CACHE.clear()
    pasados = locals().get("pasados", 0)
    crud.log(0, int(request.state.op["id"]), f"Equivalencia de vendedor «{texto}» → {pid or 'sin asignar'}" + (f" · {pasados} clientes pasados a DNI" if pasados else ""))
    vuelta = f.get("ver") or "pendientes"
    return RedirectResponse(f"/erp/vendedores?ver={quote(vuelta)}&ok=" + quote(f"«{texto}» guardado" + (f": {pasados} clientes ahora tienen el DNI del vendedor" if pasados else "")), status_code=303)


@r.post("/erp/vendedores/pasar-todos")
async def pasar_todos(request: Request):
    """Aplica a las fichas de los clientes todas las equivalencias ya asignadas."""
    from . import crud
    tablas()
    op = int(request.state.op["id"])
    n = 0
    with engine.begin() as c:
        for a in c.execute(text("SELECT texto, personal_id FROM iw_crm_vendedor_alias WHERE personal_id IS NOT NULL")).mappings().all():
            n += pasar_a_dni(c, a["texto"], int(a["personal_id"]), op)
    _CACHE.clear()
    crud.log(0, op, f"Equivalencias de vendedor aplicadas: {n} clientes pasaron del nombre escrito al DNI del vendedor")
    return RedirectResponse("/erp/vendedores?ver=todos&ok=" + quote(f"{n} clientes ahora tienen el DNI de su vendedor"), status_code=303)
