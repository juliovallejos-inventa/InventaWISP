"""Gestión de Red › Routers › Reparar: deja en el MikroTik lo que falta de los clientes de ese router según Inventa ISP.

Igual que Proteger (Julio 23/12): la ventana lee el router, explica cada grupo de cambios y a quién afecta, muestra las líneas
exactas y solo aplica esas mismas líneas cuando el operador confirma.
1) Perfiles de los planes de sus clientes: invISP_ se crean o ajustan y Mkws_ se crean; los de otro nombre solo se avisan.
   A los invISP_ y Mkws_ sin DNS se les pone; si ya tienen uno, no se cambia.
2) Usuarios PPPoE: crea los que faltan; en los que existen corrige perfil e IP. No cambia claves, no borra y no cierra sesiones.
3) Lista 'morosos': agrega los suspendidos que falten (solo en routers con corte autorizado). No quita a nadie.
Solo escribe en routers con alta automática (iw_ajustes 'aprovisionar_routers'); en los demás solo muestra.
"""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

from . import crud, mikrotik, provision
from .db import engine, fila, filas
from .proteger import _error, _huella, _operador, _q

r = APIRouter()
PERFIL, SECRET, MOROSOS = "/ppp/profile", "/ppp/secret", "/ip/firewall/address-list"
MAX_ERRORES = 30  # los que se muestran en pantalla
# clave: (título, qué hace, a quién afecta, afecta al momento)
GRUPOS = {
    "corte": ("Cortar clientes suspendidos", f"Agrega su IP a la lista «{provision.LISTA_CORTE}»: en Inventa ISP están SUSPENDIDOS, pero en el router no están cortados.",
              "Se quedan sin navegar apenas se aplica.", True),
    "perfil_nuevo": ("Crear perfiles de velocidad", "Crea en el router el perfil del plan, con su velocidad y su DNS.",
                     "No afecta a nadie por sí solo: lo usan los usuarios que se creen o cambien abajo.", False),
    "perfil_vel": ("Ajustar la velocidad de perfiles", "Cambia la velocidad del perfil para que sea la del plan en Inventa ISP.",
                   "Cambia para todos los clientes con ese perfil. Los conectados siguen igual hasta que vuelvan a conectar.", False),
    "perfil_dns": ("Poner DNS a los perfiles", f"Pone {provision.DNS_PPP} en los perfiles que no tienen DNS. Los que ya tienen uno no se tocan.",
                   "Sirve a todos los clientes con ese perfil. Los conectados siguen igual hasta que vuelvan a conectar.", False),
    "usuario_nuevo": ("Crear usuarios PPPoE", "Crea el usuario que está en Inventa ISP y no existe en el router, con la clave de su ficha.",
                      "No afecta a los que ya están conectados. Permite que ese cliente conecte con su usuario.", False),
    "usuario_cambio": ("Corregir usuarios PPPoE", "Le pone al usuario el perfil (velocidad) y la IP que dice su ficha.",
                       "No se corta su sesión: los conectados toman el cambio cuando vuelvan a conectar.", False),
}


# ---------------------------------------------------------------- plan (sin tocar el router)
def leer(api) -> dict:
    """Lo que necesita el plan, solo con lecturas."""
    return {"perfiles": api.leer(f"{PERFIL}/print"), "secrets": api.leer(f"{SECRET}/print", "=.proplist=.id,name,profile,remote-address,disabled"),
            "morosos": api.leer(f"{MOROSOS}/print", f"?list={provision.LISTA_CORTE}"),
            "conectados": {x.get("name") for x in api.leer("/ppp/active/print", "=.proplist=name")}}


def servicios(rid: int) -> list[dict]:
    provision.tabla_plan()
    return filas("SELECT s.id, s.idcliente, s.nodo, s.pppuser, s.ppppass, s.ip, p.profile, p.plan, s.idperfil, p.velocidad, p.limitat, "
                 "u.nombre, u.estado, COALESCE(x.vel_en,'mikrotik') vel_en FROM tblservicios s JOIN usuarios u ON u.id=s.idcliente "
                 "LEFT JOIN perfiles p ON p.id=s.idperfil LEFT JOIN iw_plan_extra x ON x.perfil_id=s.idperfil "
                 "WHERE s.nodo=:n AND u.estado<>'RETIRADO' AND COALESCE(s.pppuser,'')<>'' ORDER BY s.id", n=rid)


def _linea(ruta: str, campos: dict, busca: str = "") -> str:
    """Como se escribiría en la terminal del router. La clave PPPoE no se muestra."""
    que = f"set [find where name={_q(busca)}]" if busca else "add"
    return f"/{ruta.strip('/').replace('/', ' ')} {que} " + " ".join(f"{k}=" + ("(clave de su ficha)" if k == "password" else _q(v)) for k, v in campos.items())


def _planear_perfiles(servs: list[dict], perfiles: list[dict]) -> tuple[list[dict], list[str], dict[int, str]]:
    """(operaciones, avisos, {plan: perfil que usarán sus usuarios}); el perfil queda en "" si no existe ni se puede crear."""
    ops, avisos, perfil_de, vistos = [], [], {}, {}
    hay = {p.get("name"): p for p in perfiles}
    for s in {int(x["idperfil"] or 0): x for x in servs}.values():
        pid = int(s["idperfil"] or 0)
        nom, plan = s["profile"] or (f"Mkws_profile_{pid}" if pid else ""), s["plan"] or "sin plan"
        perfil_de[pid] = nom
        rate = provision._rate(s) if s["vel_en"] != "olt" else ""
        if nom in vistos:
            if nom.startswith(provision.PREFIJO) and vistos[nom][0] != rate:
                avisos.append(f"Los planes {vistos[nom][1]} y {plan} usan el mismo perfil {nom} con velocidades distintas: solo se toma en cuenta la de {vistos[nom][1]}.")
            continue
        vistos[nom] = (rate, plan)
        ex, vel = hay.get(nom), rate or "sin límite (la velocidad la pone la OLT)"
        if not nom:
            avisos.append("Hay clientes sin plan: no se les puede poner un perfil.")
        elif nom.startswith((provision.PREFIJO, "Mkws_profile_")) and not rate and s["vel_en"] != "olt":
            avisos.append(f"El plan {plan} no tiene una velocidad válida: su perfil {nom} no se toca.")
            if ex is None:
                perfil_de[pid] = ""
        elif ex is None and nom.startswith((provision.PREFIJO, "Mkws_profile_")):
            campos = provision.campos_perfil(nom, rate, perfiles)
            ops.append({"grupo": "perfil_nuevo", "ruta": PERFIL, "campos": campos, "que": f"{nom} · plan {plan} · {vel}", "linea": _linea(PERFIL, campos)})
        elif ex is None:
            perfil_de[pid] = ""
            avisos.append(f"El perfil {nom} (plan {plan}) no existe en el router y Reparar no lo crea: créalo a mano o ponle nombre corto al plan.")
        elif nom.startswith(provision.PREFIJO) and (ex.get("rate-limit") or "") != rate:
            campos = {"rate-limit": rate}
            ops.append({"grupo": "perfil_vel", "ruta": PERFIL, "id": ex[".id"], "campos": campos, "linea": _linea(PERFIL, campos, nom),
                        "que": f"{nom} · plan {plan} · de {ex.get('rate-limit') or 'sin límite'} a {vel}"})
        if ex and nom.startswith((provision.PREFIJO, "Mkws_profile_")) and not ex.get("dns-server"):
            campos = {"dns-server": provision.DNS_PPP}
            ops.append({"grupo": "perfil_dns", "ruta": PERFIL, "id": ex[".id"], "campos": campos, "linea": _linea(PERFIL, campos, nom),
                        "que": f"{nom} · plan {plan} · sin DNS"})
    for pid, nom in perfil_de.items():  # planes que comparten un perfil que no existirá
        if nom and nom not in hay and not any(o["campos"].get("name") == nom for o in ops):
            perfil_de[pid] = ""
    return ops, avisos, perfil_de


def planear(servs: list[dict], d: dict, corte: bool) -> dict:
    """Lo que falta en el router, en el orden en que se aplica: perfiles, usuarios y cortes. Repetirlo no duplica nada."""
    ops, avisos, perfil_de = _planear_perfiles(servs, d["perfiles"])
    secretos = {x.get("name"): x for x in d["secrets"]}
    ip_de = {x["remote-address"]: x.get("name") for x in d["secrets"] if x.get("remote-address")}
    ips_corte = {x.get("address") for x in d["morosos"]}
    marcas = {x.get("comment"): x.get("address") for x in d["morosos"]}
    vistos, sin_corte = set(), 0
    for s in servs:
        u, ip, nom = s["pppuser"], provision._ip1(s["ip"]), perfil_de.get(int(s["idperfil"] or 0), "")
        quien = {"cliente": s["nombre"], "conectado": u in d["conectados"]}
        ex = secretos.get(u)
        if u in vistos:
            avisos.append(f"El usuario {u} está en más de un servicio de este router: el de {s['nombre']} no se toca. Revisa las fichas.")
        elif ex is None and not nom:
            avisos.append(f"No se crea el usuario {u} ({s['nombre']}): su plan no tiene perfil en el router.")
        else:
            campos = {}
            if ex is None:
                campos = {"name": u, "password": s["ppppass"] or "", "profile": nom, "service": "pppoe", "comment": f"InventaWISP: {s['nombre']}",
                          **({"remote-address": ip} if ip else {})}
                ops.append({"grupo": "usuario_nuevo", "ruta": SECRET, "campos": campos, "linea": _linea(SECRET, campos), "servicio": (s["id"], u, ip), **quien,
                            "que": f"{u} · {s['nombre']} · perfil {nom}" + (f" · IP {ip}" if ip else "")})
            else:
                if nom and ex.get("profile") != nom:
                    campos["profile"] = nom
                if ip and (ex.get("remote-address") or "") != ip:
                    campos["remote-address"] = ip
                if campos:
                    cambia = [f"{t} de {ex.get(k) or 'ninguno'} a {campos[k]}" for k, t in (("profile", "perfil"), ("remote-address", "IP")) if k in campos]
                    ops.append({"grupo": "usuario_cambio", "ruta": SECRET, "id": ex[".id"], "campos": campos, "linea": _linea(SECRET, campos, u), **quien,
                                "que": f"{u} · {s['nombre']} · " + " · ".join(cambia)})
                if ex.get("disabled") == "true" and s["estado"] == "ACTIVO":
                    avisos.append(f"El usuario {u} ({s['nombre']}) está deshabilitado en el router. Reparar no lo habilita.")
            if "remote-address" in campos and ip_de.get(ip, u) != u:
                avisos.append(f"La IP {ip} de {u} ({s['nombre']}) hoy la tiene en el router el usuario {ip_de[ip]}. Revísalo antes de aplicar.")
        vistos.add(u)
        if s["estado"] == "SUSPENDIDO" and ip and ip not in ips_corte:
            marca = provision._marca(s["id"])
            if not corte:
                sin_corte += 1
            elif marca in marcas:
                avisos.append(f"{s['nombre']} ya está en «{provision.LISTA_CORTE}» con otra IP ({marcas[marca]}) y en su ficha tiene {ip}. Reparar no lo cambia.")
            else:
                ips_corte.add(ip)
                campos = {"list": provision.LISTA_CORTE, "address": ip, "comment": marca}
                ops.append({"grupo": "corte", "ruta": MOROSOS, "campos": campos, "linea": _linea(MOROSOS, campos), "que": f"{s['nombre']} · {u} · IP {ip}", **quien})
    if sin_corte:
        avisos.append(f"Clientes suspendidos que no están cortados en el router: {sin_corte}. Este router no tiene el corte autorizado, así que no se tocan.")
    return {"ops": ops, "avisos": avisos, "huella": _huella([o["linea"] for o in ops])}


def previa(plan: dict, total: int, puede: bool) -> dict:
    """El plan para la pantalla, agrupado y explicado (sin claves). Lo que corta clientes va primero."""
    grupos = []
    for clave, (titulo, que, efecto, ya) in GRUPOS.items():
        if xs := [o for o in plan["ops"] if o["grupo"] == clave]:
            grupos.append({"titulo": titulo, "que": que, "efecto": efecto, "urgente": ya, "conectados": sum(bool(o.get("conectado")) for o in xs),
                           "por_cliente": "cliente" in xs[0], "items": [{"que": o["que"], "conectado": bool(o.get("conectado"))} for o in xs]})
    return {"grupos": grupos, "lineas": [o["linea"] for o in plan["ops"]], "avisos": plan["avisos"], "huella": plan["huella"], "servicios": total, "puede": puede,
            "cortes": sum(o["grupo"] == "corte" for o in plan["ops"])}


# ---------------------------------------------------------------- escritura
def aplicar(api, rid: int, ops: list[dict]) -> tuple[int, list[str]]:
    """Ejecuta las operaciones de la vista previa. Un rechazo del router no detiene las demás; si se pierde la conexión, se
    detiene ahí. Devuelve (cuántas quedaron aplicadas, errores)."""
    provision._tabla()
    hechas, errores = 0, []
    for op in ops:
        palabras = [f"{op['ruta']}/set", f"=.id={op['id']}"] if "id" in op else [f"{op['ruta']}/add"]
        try:
            provision._cmd(api, palabras + [f"={k}={v}" for k, v in op["campos"].items()])
        except OSError as e:
            errores.append(f"Se perdió la conexión en «{op['que']}» ({e}). Lo que seguía no se aplicó.")
            break
        except Exception as e:  # noqa: BLE001
            errores.append(f"{op['que']}: {e}")
            continue
        hechas += 1
        if "servicio" in op:
            sid, usuario, ip = op["servicio"]
            with engine.begin() as c:
                c.execute(text("REPLACE INTO iw_mk_objetos (servicio_id, router, pppuser, ip) VALUES (:s, :r, :u, :ip)"),
                          {"s": sid, "r": rid, "u": usuario, "ip": ip})
    return hechas, errores


# ---------------------------------------------------------------- pantalla
@r.get("/red/routers/{rid:int}/reparar")
def ventana(request: Request, rid: int):
    from .main import pagina
    sv = fila("SELECT id, nodo FROM server WHERE id=:i", i=rid)
    if not sv:
        return RedirectResponse("/red/routers", status_code=303)
    return pagina(request, "router_reparar.html", titulo=f"Reparar · {sv['nodo']}", sv=sv)


@r.post("/red/routers/{rid:int}/reparar")
async def reparar(request: Request, rid: int):
    """Sin huella: vista previa. Con la huella de la vista previa: aplica, solo si las líneas siguen siendo las mismas."""
    from starlette.concurrency import run_in_threadpool
    f = await request.form()
    return await run_in_threadpool(_reparar, rid, _operador(request), str(f.get("huella") or ""))


def _reparar(rid: int, op: int, huella: str):
    sv = fila("SELECT nodo FROM server WHERE id=:i", i=rid)
    if not sv:
        return _error("Router no encontrado")
    puede = provision.habilitado(rid)
    if huella and not puede:
        return _error("Este router no tiene activada el alta automática PPPoE: no se aplica nada")
    try:
        api = mikrotik.conectar(rid)
    except Exception as e:  # noqa: BLE001
        return _error(f"No se pudo conectar con el router: {e}")
    try:
        servs = servicios(rid)
        plan = planear(servs, leer(api), provision.corte_habilitado(rid))
        vista = previa(plan, len(servs), puede)
        if not huella:
            return JSONResponse({"ok": True, **vista})
        if huella != plan["huella"]:
            return _error("Algo cambió en el router o en los clientes desde la vista previa y no se aplicó nada. Revisa la lista nueva y confirma otra vez.", previa=vista)
        hechas, errores = aplicar(api, rid, plan["ops"])
    except Exception as e:  # noqa: BLE001
        return _error(f"No se pudo leer el router: {e}")
    finally:
        api.cerrar()
    res = f"{hechas} de {len(plan['ops'])} cambios aplicados"
    crud.log(0, op, f"Reparar router {sv['nodo']}: {res}" + (f", {len(errores)} con error" if errores else ""))
    if errores:
        return _error(f"{res}. No se pudo:\n" + "\n".join(errores[:MAX_ERRORES]) + (f"\n… y {len(errores) - MAX_ERRORES} más" if len(errores) > MAX_ERRORES else ""))
    return JSONResponse({"ok": True, "aplicado": True, "salida": f"Listo: {res} en {sv['nodo']}."})
