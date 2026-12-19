"""Tareas (agenda de trabajo), igual que MikroWISP: lista por fecha y estado, Todas/Mis tareas,
y formulario con subtareas (guardadas en el formato serializado de MikroWISP)."""
from datetime import date, datetime
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud, phpser
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()
ESTADOS = [("0", "PENDIENTE"), ("1", "CERRADO"), ("2", "EN CURSO")]
COLORES = {"0": "#e69a28", "1": "#43a047", "2": "#2f6fd6"}


def _sinc_ordenes():
    """Julio 19/12: lo de planta creado o cambiado en Tareas pasa al momento a Órdenes y avisa al grupo de planta."""
    import threading
    from . import ordenes

    def _f():
        try:
            ordenes.sincronizar_tareas(True)
        except Exception as e:  # noqa: BLE001
            print(f"[tareas] sincronizar: {e}", flush=True)
    threading.Thread(target=_f, daemon=True).start()


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""), error=request.query_params.get("error", ""), **ctx)


# ---------------------------------------------------------------- alcance de un jefe (Julio, 07/12)
def _alcance(request):
    """None = ve y asigna todo (como MikroWISP). Para un jefe del ERP (jefe de planta, supervisor, jefe de ventas):
    {"ops": operadores a los que puede asignar (él y su equipo con usuario), "sin": su gente sin usuario,
     "deps": departamentos permitidos (jefe de planta: Planta externa / interna) o None}."""
    from . import crm
    from . import ventas_campo as vc
    al = crm._alcance_personal(request)
    if al is None:
        return None
    rama, lid = al
    gente = filas("SELECT p.id, p.nombre, p.rol, p.operador_id, l.estado FROM iw_crm_personal p LEFT JOIN login l ON l.id=p.operador_id "
                  "WHERE p.interno=0 AND p.activo=1 AND (p.creado_por=:l" + (f" OR p.id IN ({','.join(map(str, rama))})" if rama else "") + ") "
                  "ORDER BY p.nombre", l=lid)
    ops = {lid: (fila("SELECT nombre FROM login WHERE id=:i", i=lid) or {}).get("nombre") or "Yo"}
    sin = []
    for g in gente:
        if g["operador_id"] and int(g["operador_id"]) == lid:
            continue
        if g["operador_id"] and g["estado"] is not None:
            if int(g["estado"] or 0) == 1:
                ops[int(g["operador_id"])] = g["nombre"]
        else:
            sin.append(g)
    me = vc.yo(request)
    rol = (me or {}).get("rol") or (fila("SELECT perfil FROM iw_erp_acceso WHERE login_id=:i", i=lid) or {}).get("perfil") or ""
    deps = None
    if rol == "jefe_planta":
        from . import ordenes
        ordenes.tablas()
        deps = [ordenes._depto(t) for t in ordenes.DEPTOS]
    return {"ops": ops, "sin": sin, "deps": deps}


def _en_alcance(alc, t) -> bool:
    if alc is None or not t:
        return True
    return int(t.get("operador") or 0) in alc["ops"] or (alc["deps"] is not None and int(t.get("departamento") or 0) in alc["deps"])


def _aviso_sin(alc, volver: str) -> str:
    """Aviso con su gente sin usuario y botón para crearle el acceso (así puede recibir trabajo)."""
    import html as _h
    if not alc or not alc["sin"]:
        return ""
    filas_ = "".join(
        f'<li>{_h.escape(g["nombre"])} <button class="btn chico" formaction="/erp/personal/{int(g["id"])}/acceso-equipo" formmethod="post" '
        f'formnovalidate name="volver_acc" value="{_h.escape(volver)}" onclick="return confirm(\'¿Crear acceso para {_h.escape(g["nombre"])}? '
        f'Usuario y contraseña inicial: su DNI.\')"><i class="fa-solid fa-user-plus"></i> Crear acceso</button></li>' for g in alc["sin"])
    return ('<div class="aviso" style="margin:0 0 10px"><i class="fa-solid fa-circle-info"></i> Solo puedes asignar a tu equipo. '
            f'Estas personas aún <b>no tienen acceso</b> al sistema y no se les puede asignar trabajo hasta que se lo crees:'
            f'<ul style="margin:6px 0 0 18px;display:grid;gap:4px">{filas_}</ul></div>')


@r.get("/tareas")
def lista(request: Request, fecha: str = "", estado: str = "", mias: int = 0, vista: str = ""):
    from datetime import date as _d
    if "fecha" not in request.query_params:
        fecha = _d.today().isoformat()  # como MikroWISP: por defecto las tareas de hoy (la X quita el filtro)
    cond, p = ["1=1"], {}
    if fecha:
        cond.append("DATE(t.fecha_inicio)=:f"); p["f"] = fecha
    if estado != "":
        cond.append("t.estado=:e"); p["e"] = estado
    if mias:
        cond.append("t.operador=:o"); p["o"] = request.state.op["id"]
    alc = _alcance(request)
    if alc is not None:  # un jefe ve las tareas de su equipo (y, el de planta, las de sus departamentos)
        cond.append("(t.operador IN (" + ",".join(map(str, alc["ops"])) + ")"
                    + (" OR t.departamento IN (" + ",".join(map(str, alc["deps"])) + ")" if alc["deps"] else "") + ")")
    filas_ = filas(f"SELECT t.id, t.titulo, t.estado, t.fecha_inicio, t.horas, t.minutos, l.nombre operador, d.dp departamento, "
                   f"u.nombre cliente FROM tareas t LEFT JOIN login l ON l.id=t.operador LEFT JOIN departamentos d ON d.id=t.departamento "
                   f"LEFT JOIN usuarios u ON u.id=t.cliente WHERE {' AND '.join(cond)} ORDER BY t.fecha_inicio DESC LIMIT 300", **p)
    for x in filas_:
        e = str(x["estado"])
        x["estado"], x["estado_color"] = dict(ESTADOS).get(e, e), COLORES.get(e)
        x["duracion"] = f"{int(x['horas'] or 0)}h {int(x['minutos'] or 0)}m"
    q = lambda **k: "/tareas?" + "&".join(f"{a}={b}" for a, b in {"fecha": fecha, "mias": mias, "vista": vista, "estado": estado, **k}.items() if b not in ("", 0, None))  # noqa: E731
    antes = (f'<div class="ta-top"><a class="btn" href="/tareas/nueva"><i class="fa-solid fa-plus"></i> Agregar Tarea</a>'
             f'<span class="ta-der"><span class="grupo"><a class="btn {"prim" if not mias else ""}" href="{q(mias=0)}">Todas las tareas</a>'
             f'<a class="btn {"prim" if mias else ""}" href="{q(mias=1)}">Mis Tareas</a></span>'
             f'<span class="grupo"><a class="btn {"prim" if vista == "crono" else ""}" href="{q(vista="crono")}">Cronología</a>'
             f'<a class="btn {"prim" if vista != "crono" else ""}" href="{q(vista="")}">Tareas</a></span></span></div>'
             '<style>.ta-top{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:10px}.ta-der{display:flex;gap:12px;flex-wrap:wrap}</style>')
    barra = (f'<form style="display:flex;gap:6px;align-items:center;margin:0 0 0 auto" onchange="this.submit()"><input type="hidden" name="mias" value="{mias}">'
             f'<input type="hidden" name="vista" value="{vista}"><a href="/tareas?fecha=&mias={mias}" title="Quitar fecha" style="color:#333;font-size:16px">'
             f'<i class="fa-solid fa-xmark"></i></a><input class="f" type="date" name="fecha" value="{fecha}">'
             '<select class="f" name="estado"><option value="">Estado</option>' +
             "".join(f'<option value="{v}" {"selected" if v == estado else ""}>{t}</option>' for v, t in ESTADOS) + "</select></form>")
    if vista == "crono":
        import html as _h
        dias = {}
        for x in filas_:
            dias.setdefault(str(x["fecha_inicio"])[:10], []).append(x)
        crono = "".join(f'<h3 class="subt">{d}</h3>' + "".join(
            f'<div class="crono-i"><span class="crono-h">{str(x["fecha_inicio"])[11:16]}</span><span class="lbl" style="background:{x["estado_color"]}">'
            f'{x["estado"]}</span> <a href="/tareas/{int(x["id"])}" data-modal="md">{_h.escape(x["titulo"] or "")}</a> '
            f'<small>{_h.escape(x["operador"] or "")} · {x["duracion"]}{" · " + _h.escape(x["cliente"]) if x["cliente"] else ""}</small></div>'
            for x in sorted(v, key=lambda y: str(y["fecha_inicio"]))) for d, v in sorted(dias.items(), reverse=True)) or "<p>No hay tareas.</p>"
        crono += '<style>.crono-i{padding:8px 10px;border-left:3px solid #2f6fd6;margin:0 0 6px 6px;background:#f7f9fb}.crono-h{font-weight:700;margin-right:8px}</style>'
        return _pagina(request, "lista.html", titulo="Tareas · Cronología", pk="id", filas=[], columnas=[], antes=antes, pie=crono,
                       arriba=barra.replace("margin:0 0 0 auto", "margin:0 0 12px auto"))
    return _pagina(request, "lista.html", titulo="Tareas", pk="id", filas=filas_, antes=antes, barra=barra,
                   columnas=[("titulo", "Título", "link"), ("estado", "Estado", "lbl"), ("fecha_inicio", "Fecha", ""),
                             ("duracion", "Duración", ""), ("operador", "Operador", ""), ("departamento", "Departamento", ""),
                             ("cliente", "Cliente", "")],
                   url_editar="/tareas/{id}", url_eliminar="/tareas/{id}/eliminar")


def _clientes_opc(actual=0):
    """Cliente de la tarea (Julio 17/12): 0 = trabajos internos u otros; los demás se buscan en el servidor mientras se escribe
    (antes venían los 4 000+ clientes en la página: 445 KB)."""
    out = [("0", "— Trabajos internos / otros —")]
    x = fila("SELECT id, nombre, cedula, estado FROM usuarios WHERE id=:i", i=int(actual or 0)) if actual else None
    if x:
        out.append((str(int(x["id"])), f"{x['nombre']} (Nº {int(x['id'])}){' · ' + x['estado'] if x['estado'] != 'ACTIVO' else ''}"))
    return out


_JS_CLIENTE = r"""(()=>{const c=document.querySelector('select[name=cliente]'),p=document.querySelector('[name=para]');if(!c)return;
c.removeAttribute('data-buscar');c.style.display='none';
const E=t=>{const d=document.createElement('div');d.textContent=t==null?'':t;return d.innerHTML};
const w=document.createElement('div');w.style.position='relative';c.after(w);
const q=document.createElement('input');q.className='f';q.style.width='100%';q.placeholder='DNI, Nº o nombre del cliente (vacío = trabajo interno / otros)';q.autocomplete='off';
const dd=document.createElement('div');dd.className='tc-dd';dd.hidden=true;const sel=document.createElement('div');sel.className='tc-sel';w.append(q,dd,sel);
const pd=p?p.closest('div'):null,pl=pd&&pd.previousElementSibling&&pd.previousElementSibling.tagName==='LABEL'?pd.previousElementSibling:null;
const pon=(n,v)=>{const f=document.querySelector('[name='+n+']');if(f&&v&&!f.value)f.value=v};
const ver=()=>{const otro=(c.value||'0')==='0';if(pd){pd.style.display=otro?'':'none';if(pl)pl.style.display=otro?'':'none';if(!otro)p.value=''}};
const fijar=(v,t)=>{if(![...c.options].some(o=>o.value===v))c.add(new Option(t,v));c.value=v;ver()};
const pinta=()=>{const o=c.options[c.selectedIndex];if(c.value&&c.value!=='0'){sel.innerHTML='<b>'+E(o.text)+'</b> <a href="javascript:;">Quitar cliente</a>';sel.querySelector('a').onclick=quitar;q.value='';q.style.display='none'}else{sel.innerHTML='';q.style.display=''}};
function quitar(){fijar('0','');pinta();q.focus()}
let res=[],t=null;
async function buscar(){const v=q.value.trim();if(v.length<3){dd.hidden=true;return}
 try{res=await (await fetch('/tareas/cliente.json?q='+encodeURIComponent(v))).json()}catch(e){return}
 if(q.value.trim()!==v)return;
 dd.innerHTML=res.map((u,i)=>'<div data-i="'+i+'"><b>'+E(u.nombre)+'</b> · DNI '+E(u.dni)+' · Nº '+u.id+'<small>'+E(u.direccion)+(u.telefono?' · '+E(u.telefono):'')+' · '+u.n_serv+' servicio'+(u.n_serv===1?'':'s')+(u.gps?' · con ubicación GPS':'')+(u.estado&&u.estado!=='ACTIVO'?' · '+E(u.estado):'')+'</small></div>').join('')
  +'<div data-n="1" class="tc-dn">+ No es cliente: trabajo interno u otros (indicar para quién)</div>';dd.hidden=false}
function elegir(u){dd.hidden=true;fijar(String(u.id),u.nombre+' (Nº '+u.id+') · DNI '+u.dni);pon('direccion',u.direccion);pon('gps',u.gps);pinta()}
function otro(){dd.hidden=true;const n=q.value.trim();q.value='';fijar('0','');pinta();if(p){if(n&&!/^\d+$/.test(n)&&!p.value)p.value=n;p.focus()}}
q.addEventListener('input',()=>{clearTimeout(t);t=setTimeout(buscar,300)});
dd.addEventListener('mousedown',e=>{const d=e.target.closest('[data-i],[data-n]');if(!d)return;e.preventDefault();d.dataset.n?otro():elegir(res[+d.dataset.i])});
q.addEventListener('blur',()=>setTimeout(()=>dd.hidden=true,150));
q.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();if(!dd.hidden&&res.length)elegir(res[0])}});
const st=document.createElement('style');st.textContent='.tc-dd{position:absolute;z-index:50;left:0;right:0;top:100%;background:var(--fondo-panel,#fff);border:1px solid var(--borde,#cfd6de);border-radius:6px;box-shadow:0 6px 18px rgba(0,0,0,.15);max-height:330px;overflow:auto}.tc-dd div{padding:8px 10px;border-bottom:1px solid var(--borde,#eef1f4);cursor:pointer}.tc-dd div:hover{background:rgba(47,111,214,.08)}.tc-dd small{display:block;color:#6b7785}.tc-dd .tc-dn{color:#2f6fd6;font-weight:600}.tc-sel{margin-top:4px;font-size:13px}.tc-sel a{margin-left:8px;color:#c9372c}';
document.head.append(st);ver();pinta();
// Julio 18/12: en Planta externa / interna el título empieza con el código PEXT/PINT-DDMMAAAA-NNN // y luego lo que escribas
const dp=document.querySelector('[name=departamento]'),ti=document.querySelector('[name=titulo]'),RX=/^\s*P(EXT|INT)-\d{8}-\d{3}\s*(\/\/)?\s*/;
if(dp&&ti){const cod=async()=>{let c='';try{c=(await (await fetch('/tareas/codigo.json?dep='+encodeURIComponent(dp.value||0))).json()).codigo||''}catch(e){}
  const resto=ti.value.replace(RX,'');if(c){if(!RX.test(ti.value)||ti.value.slice(0,4)!==c.slice(0,4))ti.value=c+' // '+resto}else ti.value=resto};
 dp.addEventListener('change',cod);if(!ti.value)cod()}})()"""


def _separar_para(desc: str) -> tuple[str, str]:
    """La primera línea «Para: …» de la descripción (trabajos internos u otros) va a su propio campo al editar."""
    s = desc or ""
    for pre in ("Para: ", "<p>Para: "):
        if s.startswith(pre):
            linea, _, resto = s[len(pre):].partition("\n")
            linea = linea.replace("</p>", "").strip()
            return linea, resto
    return "", s


def _grupos(alc=None, cliente_actual=0):
    if alc is None:
        ops = [("0", "Ninguno")] + [(str(x["id"]), x["nombre"]) for x in filas("SELECT id, nombre FROM login WHERE estado=1 ORDER BY nombre")]
        dps = [("0", "Ninguno")] + [(str(x["id"]), x["dp"]) for x in filas("SELECT id, dp FROM departamentos ORDER BY id")]
    else:
        ops = [("0", "Ninguno")] + sorted(((str(k), n) for k, n in alc["ops"].items()), key=lambda z: (z[1] or "").lower())
        dps = ([] if alc["deps"] else [("0", "Ninguno")]) + [(str(x["id"]), x["dp"]) for x in filas("SELECT id, dp FROM departamentos ORDER BY id")
                                                              if alc["deps"] is None or int(x["id"]) in alc["deps"]]
    return [("Nueva Tarea", [
        Campo("titulo", "Título", requerido=True), Campo("estado", "Estado", "select", ESTADOS),
        Campo("fecha_inicio", "Fecha", ayuda="AAAA-MM-DD HH:MM", requerido=True), Campo("departamento", "Departamento", "select", dps),
        Campo("horas", "Duración (horas)", "select", [(str(i), str(i)) for i in range(0, 24)]),
        Campo("minutos", "Duración (minutos)", "select", [(str(i), str(i)) for i in range(0, 60, 5)]),
        Campo("operador", "Operador", "select", ops), Campo("cliente", "Cliente", "select", _clientes_opc(cliente_actual), remoto="/clientes/buscar.json?n=20",
                                                       ayuda="Escribe nombre, DNI o Nº para buscar. «Trabajos internos / otros» si no es de un cliente."),
        Campo("para", "Para quién / dónde", placeholder="Ej.: Oficina central, Nodo Pimentel, Municipalidad, Juan Pérez",
              ayuda="Solo para trabajos internos u otros: a quién o dónde es el trabajo."),
        Campo("direccion", "Dirección"), Campo("gps", "GPS", ayuda="Latitud,Longitud"), Campo("descripcion", "Descripción", "area"),
        Campo("subtareas", "Subtareas", "area", ayuda="Una por línea. Marca con [x] al inicio las terminadas.")])]


@r.get("/tareas/codigo.json")
def codigo_json(request: Request, dep: int = 0):
    """Código PEXT/PINT-DDMMAAAA-NNN que tendrá la tarea si es de planta (Julio 18/12): va al inicio del título."""
    from fastapi.responses import JSONResponse
    from . import ordenes
    ordenes.tablas()
    nom = valor("SELECT dp FROM departamentos WHERE id=:i", i=dep) or ""
    tipo = next((t for t, n in ordenes.DEPTOS.items() if n == nom), "")
    return JSONResponse({"codigo": ordenes.proximo_codigo(tipo) if tipo else ""})


@r.get("/tareas/cliente.json")
def cliente_json(request: Request, q: str = ""):
    """Buscador de clientes de la tarea, igual al de Órdenes de trabajo (Julio 18/12): DNI, Nº o nombre, con dirección y GPS."""
    from fastapi.responses import JSONResponse
    from . import ordenes
    q = " ".join(q.split())[:60]
    if len(q) < 3:
        return JSONResponse([])
    if q.isdigit():
        rows = filas("SELECT id, nombre, cedula, direccion_principal, movil, telefono, estado FROM usuarios WHERE id=:i OR cedula LIKE :c "
                     "ORDER BY id=:i DESC, cedula=:q DESC LIMIT 8", i=int(q), c=q + "%", q=q)
    else:
        rows = filas("SELECT id, nombre, cedula, direccion_principal, movil, telefono, estado FROM usuarios WHERE nombre LIKE :n "
                     "ORDER BY estado='ACTIVO' DESC, nombre LIMIT 8", n="%" + q.replace("%", "") + "%")
    out = []
    for u in rows:
        sv = ordenes._servicios_cli(int(u["id"]))
        gps = next((x["coordenadas"] for x in sv if "," in (x["coordenadas"] or "")), "")
        out.append({"id": int(u["id"]), "nombre": u["nombre"] or "", "dni": u["cedula"] or "", "estado": u["estado"] or "",
                    "direccion": u["direccion_principal"] or "", "telefono": " / ".join(x for x in (u["movil"], u["telefono"]) if x),
                    "n_serv": len(sv), "gps": gps})
    return JSONResponse(out)


@r.get("/tareas/nueva")
@r.get("/tareas/{tid:int}")
def form(request: Request, tid: int = 0):
    v = dict(fila("SELECT * FROM tareas WHERE id=:i", i=tid) or {}) if tid else {
        "estado": "0", "fecha_inicio": datetime.now().strftime("%Y-%m-%d %H:%M"), "horas": "1", "minutos": "0", "cliente": "0"}
    alc = _alcance(request)
    if tid and not _en_alcance(alc, v):
        return RedirectResponse("/tareas?error=" + quote("Esa tarea no es de tu equipo"), status_code=303)
    if tid and v:
        subs = phpser.loads(v.get("tareas") or "") or {}
        v["subtareas"] = "\n".join(("[x] " if str(s.get("estado")) == "1" else "") + str(s.get("tarea", "")) for s in subs.values())
        v["cliente"] = int(v.get("cliente") or 0)
        v["para"], v["descripcion"] = _separar_para(v.get("descripcion") or "")
    js = _JS_CLIENTE
    return _pagina(request, "form.html", titulo="Editar Tarea" if tid else "Nueva Tarea", grupos=_grupos(alc, (v or {}).get("cliente") or 0), valores=v, volver="/tareas",
                   entre_html=_aviso_sin(alc, f"/tareas/{tid or 'nueva'}"), extra_js=js)


@r.post("/tareas/nueva")
@r.post("/tareas/{tid:int}")
async def guardar(request: Request, tid: int = 0):
    try:
        alc = _alcance(request)
        if tid and not _en_alcance(alc, fila("SELECT operador, departamento FROM tareas WHERE id=:i", i=tid)):
            raise ValueError("Esa tarea no es de tu equipo")
        d = crud.valores_form([c for _, cs in _grupos(alc) for c in cs], await request.form())
        if alc is not None:
            if int(d.get("operador") or 0) and int(d["operador"]) not in alc["ops"]:
                raise ValueError("Solo puedes asignar a personas de tu equipo")
            if alc["deps"] and int(d.get("departamento") or 0) not in alc["deps"]:
                raise ValueError("Elige el departamento Planta externa o Planta interna")
        para = (d.pop("para", "") or "").strip()[:150]
        if para and not int(d.get("cliente") or 0):  # Julio 18/12: trabajos internos u otros dicen a quién o dónde
            d["descripcion"] = f"Para: {para}\n" + (d.get("descripcion") or "")
        subs = {}
        for i, linea in enumerate([x.strip() for x in (d.pop("subtareas", "") or "").splitlines() if x.strip()]):
            hecho = linea.lower().startswith("[x]")
            subs[i] = {"estado": "1" if hecho else "0", "tarea": linea[3:].strip() if hecho else linea}
        d["tareas"] = phpser.dumps(subs)
        if d["estado"] == "1" and not tid:
            d["fecha_fin"] = datetime.now()
        if not tid:
            d = crud.completar("tareas", {**d, "idproyecto": 1})
        crud.guardar("tareas", "id", tid, d)
    except Exception as e:  # noqa: BLE001
        return RedirectResponse(f"/tareas/{tid or 'nueva'}?error=" + quote(str(e)), status_code=303)
    _sinc_ordenes()
    return RedirectResponse("/tareas?ok=" + quote("Tarea guardada"), status_code=303)


@r.post("/tareas/{tid:int}/eliminar")
def eliminar(request: Request, tid: int):
    if not _en_alcance(_alcance(request), fila("SELECT operador, departamento FROM tareas WHERE id=:i", i=tid)):
        return RedirectResponse("/tareas?error=" + quote("Esa tarea no es de tu equipo"), status_code=303)
    crud.eliminar("tareas", "id", tid)
    _sinc_ordenes()
    return RedirectResponse("/tareas?ok=" + quote("Tarea eliminada"), status_code=303)
