"""Ajustes: mismos apartados que MikroWISP. Guardan en tblconfiguration y tablas propias de
MikroWISP (en la copia de la base). Las credenciales nunca se muestran: si un campo de clave
se deja vacío, se conserva la guardada.
"""
from urllib.parse import quote

import bcrypt
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from . import crud
from .crud import Campo
from .db import engine, fila, filas, valor

r = APIRouter()

ROLES = [("0", "Administrador"), ("1", "Pagos"), ("2", "Soporte técnico"), ("3", "Vendedor")]
SINO = [("on", "SI"), ("", "NO")]
DIAS = [(str(i), f"{i} Día{'s' if i != 1 else ''} antes") for i in range(0, 16)]

# (clave, ícono, nombre, ruta o None si no aplica a Inventa)
SECCIONES = [
    ("general", "fa-solid fa-building", "General", "/ajustes/general"),
    ("operadores", "fa-solid fa-user-gear", "Gestión personal", "/ajustes/operadores"),
    ("correo", "fa-regular fa-envelope", "Servidor de correo", "/ajustes/correo"),
    ("facturacion", "fa-solid fa-file-invoice-dollar", "Facturación", "/ajustes/facturacion"),
    ("fe", "fa-solid fa-receipt", "Facturación Electrónica", "/sunat"),
    ("pasarela", "fa-regular fa-credit-card", "Pasarelas de pago", "/ajustes/pasarelas"),
    ("plantillas", "fa-regular fa-file-code", "Editor plantillas", "/ajustes/plantillas-formatos"),
    ("portal", "fa-solid fa-globe", "Portal cliente", "/ajustes/portal"),
    ("push", "fa-regular fa-bell", "Notificaciones Push", None),
    ("tickets", "fa-regular fa-life-ring", "Tickets", "/ajustes/tickets"),
    ("zendesk", "fa-solid fa-headset", "Zendesk Support", None),
    ("importar", "fa-solid fa-file-import", "Importar clientes", None),
    ("masivos", "fa-solid fa-layer-group", "Cambios Masivos", "/ajustes/masivos"),
    ("predeterminado", "fa-solid fa-sliders", "Plantillas Configuración", "/ajustes/plantillas"),
    ("notificafactura", "fa-regular fa-message", "Mensajes Facturas", "/ajustes/mensajes-factura"),
    ("zonas", "fa-solid fa-location-dot", "Ubicaciones", "/ajustes/zonas"),
    ("personalizados", "fa-solid fa-list-check", "Campos personalizados", "/ajustes/campos"),
    ("sms", "fa-regular fa-comments", "Mensajeria", "/ajustes/sms"),
    ("cloud", "fa-solid fa-cloud", "Cloud", None),
    ("google", "fa-brands fa-google", "Google", "/ajustes/google"),
    ("database", "fa-solid fa-database", "Base de datos", "/ajustes/base-datos"),
    ("crontab", "fa-regular fa-clock", "Crontab", "/ajustes/crontab"),
    ("logs", "fa-solid fa-clipboard-list", "Logs", "/ajustes/logs"),
    ("sistema", "fa-solid fa-broom", "Sistema", "/ajustes/sistema"),
    ("server", "fa-solid fa-server", "Servidor", "/ajustes/servidor"),
    ("freeradius", "fa-solid fa-tower-broadcast", "Freeradius", "/ajustes/freeradius"),
    ("licencia", "fa-solid fa-key", "Licencia", None),
]


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    q = ("?ok=" + quote(ok)) if ok else (("?error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


def _todos(grupos):
    return [c for _, cs in grupos for c in cs]


@r.get("/ajustes")
def inicio(request: Request):
    tiles = "".join(
        (f'<a href="{u}" class="aj-tile"><i class="{i}"></i><span>{n}</span></a>' if u else
         f'<span class="aj-tile off" title="No lo usa Inventa"><i class="{i}"></i><span>{n}</span></span>')
        for _, i, n, u in SECCIONES)
    html = ('<style>.aj-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:14px}'
            '.aj-tile{display:flex;flex-direction:column;align-items:center;gap:10px;padding:22px 10px;border:1px solid #e2e7eb;'
            'border-radius:4px;color:#333;background:#fff;text-align:center}.aj-tile i{font-size:28px;color:#348fe2}'
            'a.aj-tile:hover{background:#f2f8fe;text-decoration:none}.aj-tile.off{opacity:.4}</style>'
            f'<div class="aj-grid">{tiles}</div>')
    return _pagina(request, "lista.html", titulo="Ajustes", pk="x", filas=[], columnas=[], pie=html,
                   nota="Los apartados atenuados son integraciones que Inventa no usa (Zendesk, OneSignal, Cloud, licencia de MikroWISP).")


# ---------------------------------------------------------------- formularios sobre tblconfiguration
FORMS = {
    "general": ("Datos de la empresa", [
        ("Datos de la empresa", [Campo("nombre_empresa", "Nombre empresa", requerido=True), Campo("ruc_empresa", "RUC"),
                                 Campo("direccion_empresa", "Dirección"), Campo("telefono_empresa", "Teléfono")]),
        ("Configuración básica", [Campo("zona_horaria", "Zona horaria", "select", [("America/Lima", "America/Lima")]),
                                  Campo("formato_fecha", "Formato de fecha")]),
        ("Notificaciones del sistema", [Campo("correo_backup", "Correo copias de seguridad", "correo"),
                                        Campo("correo_soporte", "Correo soporte", "correo"),
                                        Campo("correo_factura", "Correo facturas", "correo")]),
    ]),
    "correo": ("Datos del servidor correo", [
        ("Servidor SMTP", [Campo("correo_host", "Servidor"), Campo("correo_port", "Puerto"),
                           Campo("correo_secure", "Seguridad", "select", [("ssl", "SSL"), ("tls", "TLS"), ("", "NINGUNO")]),
                           Campo("correo_aun", "Autenticación", "select", [("true", "SI"), ("false", "NO")]),
                           Campo("correo_user", "Usuario"), Campo("correo_pass", "Contraseña", "clave")]),
        ("Límites", [Campo("limite_mail", "Límite de envío", "select", [("libre", "Sin Límites"), ("dia", "Límite por día"),
                                                                         ("hora", "Límite por hora"), ("minuto", "Límite por Minuto")]),
                     Campo("valor_limite_mail", "Cantidad", "numero"), Campo("correo_firma", "Firma", "area")]),
    ]),
    "facturacion": ("Facturación", [
        ("Moneda", [Campo("moneda_letra", "Moneda letras"), Campo("moneda_unidad", "Moneda unidad"),
                    Campo("moneda", "Símbolo")]),
        ("General", [Campo("nfacturalegal", "Siguiente Nº Fiscal", "numero"),
                     Campo("optlegal", "Insertar Nº Fiscal", "select", [("1", "Al crear factura"), ("2", "Al pagar"),
                                                                         ("3", "Número libre y al pagar")]),
                     Campo("reconexion_cliente", "Monto reconexión", "numero"), Campo("reconexion_texto", "Texto reconexión"),
                     Campo("tipo_reconexion", "Aplicar reconexión", "select", [("1", "Al suspender"), ("2", "Próxima factura")]),
                     Campo("mora_cliente", "Monto mora", "numero"), Campo("mora_texto", "Texto mora")]),
        ("Opciones", [Campo("valida_pago", "Validar pago", "select", SINO),
                      Campo("send_recibo", "Enviar recibo pagado", "select", SINO),
                      Campo("send_pagado", "Enviar factura pagada", "select", SINO),
                      Campo("facturacontinua", "Facturar suspendidos", "select", SINO),
                      Campo("sms_suspendido", "SMS al suspender", "select", SINO),
                      Campo("sms_alpagar", "SMS al pagar factura", "select", SINO),
                      Campo("send_bienvenida", "SMS de bienvenida", "select", SINO)]),
    ]),
    "portal": ("Portal cliente", [
        ("Datos del portal", [Campo("url_portal", "URL del portal"), Campo("titulo_portal", "Título"),
                              Campo("pestana", "Texto de la pestaña")]),
    ]),
    "google": ("Claves Google", [
        ("Google", [Campo("keyapigoogle", "Clave API Google (Maps)", "clave"), Campo("recapcha_web", "reCAPTCHA clave sitio"),
                    Campo("recapcha_secreta", "reCAPTCHA clave secreta", "clave")]),
    ]),
    "crontab": ("Crontab", [
        ("Notificaciones", [Campo("cron_pago1", "Recordatorio de pago #1"), Campo("cron_pago2", "Recordatorio de pago #2"),
                            Campo("cron_pago3", "Recordatorio de pago #3"), Campo("cron_pantalla", "Aviso en pantalla")]),
        ("Facturación & Corte", [Campo("cron_corte", "Aplicar corte"), Campo("cron_factura", "Crear facturas / aplicar mora"),
                                 Campo("cron_backup", "Backup")]),
    ]),
}


def _form_config(clave):
    @r.get(f"/ajustes/{clave}")
    def _ver(request: Request):
        titulo, grupos = FORMS[clave]
        valores = crud.ajustes_leer([c.nombre for c in _todos(grupos)])
        return _pagina(request, "form.html", titulo=titulo, grupos=grupos, valores=valores, volver="/ajustes")

    @r.post(f"/ajustes/{clave}")
    async def _guardar(request: Request):
        titulo, grupos = FORMS[clave]
        try:
            crud.ajustes_guardar(crud.valores_form(_todos(grupos), await request.form()))
        except ValueError as e:
            return _ir(f"/ajustes/{clave}", error=str(e))
        return _ir(f"/ajustes/{clave}", ok="Cambios guardados")


for _c in FORMS:
    _form_config(_c)


# ---------------------------------------------------------------- Gestión personal
def _campos_op():
    pops = [("%%", "Todos los Routers")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    return [("Operador", [Campo("nombre", "Nombre", requerido=True), Campo("username", "Usuario", requerido=True),
                          Campo("correo", "Email", "correo"), Campo("movil", "Teléfono móvil"),
                          Campo("nodo", "Permisos Router", "select", pops),
                          Campo("privilege", "Tipo de Operador", "select", ROLES),
                          Campo("estado", "Estado", "select", [("1", "Habilitado"), ("0", "Deshabilitado")]),
                          Campo("comision_cobro", "Comisión cobrador", "numero")]),
            ("Contraseña", [Campo("clave_nueva", "Contraseña", "clave", ayuda="Déjala vacía para no cambiarla")])]


@r.get("/ajustes/operadores")
def operadores(request: Request):
    lista = filas("SELECT id, nombre, username, correo, privilege, estado FROM login ORDER BY id")
    for x in lista:
        x["rol"] = dict(ROLES).get(str(x["privilege"]), str(x["privilege"]))
        x["est"] = "HABILITADO" if int(x["estado"] or 0) == 1 else "DESHABILITADO"
        x["est_color"] = "#00acac" if x["est"] == "HABILITADO" else "#b6c2c9"
    return _pagina(request, "lista.html", titulo="Gestión personal", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("nombre", "Nombre", "link"), ("username", "Usuario", ""),
                             ("correo", "Correo", ""), ("rol", "Rol", ""), ("est", "Estado", "lbl")],
                   url_nuevo="/ajustes/operadores/nuevo", url_editar="/ajustes/operadores/{id}")


@r.get("/ajustes/operadores/{oid:int}")
@r.get("/ajustes/operadores/nuevo")
def operador_form(request: Request, oid: int = 0):
    v = fila("SELECT id, nombre, username, correo, movil, nodo, privilege, estado, comision_cobro FROM login WHERE id=:i", i=oid) if oid else {"estado": "1", "privilege": "1", "nodo": "%%"}
    return _pagina(request, "form.html", titulo="Editar Operador" if oid else "Nuevo Operador", grupos=_campos_op(),
                   valores=v, volver="/ajustes/operadores")


@r.post("/ajustes/operadores/{oid:int}")
@r.post("/ajustes/operadores/nuevo")
async def operador_guardar(request: Request, oid: int = 0):
    form = await request.form()
    try:
        datos = crud.valores_form(_todos(_campos_op()), form)
        clave = datos.pop("clave_nueva", "")
        if not oid:
            if not clave:
                raise ValueError("La contraseña es obligatoria para un operador nuevo")
            if valor("SELECT COUNT(*) FROM login WHERE username=:u", u=datos["username"]):
                raise ValueError("Ese usuario ya existe")
            datos.update(password="", chat="", acceso="", timeout="0", mail="", api="", avatar="", color_avatar="",
                         fb="", twitter="", token_api="", recover="", dia_acceso="", inicio_acceso="", fin_acceso="",
                         new_password="", twofactor="")
        oid = crud.guardar("login", "id", oid, datos)
        if clave:
            h = bcrypt.hashpw(clave.encode(), bcrypt.gensalt()).decode()
            with engine.begin() as c:
                c.execute(text("REPLACE INTO iw_operador_clave (login_id, hash) VALUES (:i, :h)"), {"i": oid, "h": h})
    except Exception as e:  # noqa: BLE001
        return _ir(f"/ajustes/operadores/{oid or 'nuevo'}", error=str(e))
    return _ir("/ajustes/operadores", ok="Operador guardado")


# ---------------------------------------------------------------- tablas simples (CRUD)
TABLAS = {
    "pasarelas": ("Pasarelas de pago (formas de pago)", "pasarelaotros",
                  [("Forma de pago", [Campo("pasarela", "Nombre", requerido=True), Campo("dsp1", "Descripción 1"),
                                      Campo("dsp2", "Descripción 2"), Campo("dsp3", "Descripción 3"),
                                      Campo("dsp4", "Descripción 4")])],
                  [("id", "ID", ""), ("pasarela", "Tipo", "link"), ("dsp1", "Descrip. 1", ""), ("dsp2", "Descrip. 2", ""),
                   ("dsp3", "Descrip. 3", ""), ("dsp4", "Descrip. 4", "")]),
    "tickets": ("Departamentos", "departamentos",
                [("Departamento", [Campo("dp", "Nombre departamento", requerido=True), Campo("dsp", "Descripción", "area"),
                                   Campo("maildp", "Correo", "correo"), Campo("color", "Color", "color"),
                                   Campo("portal", "Visible en portal", "check")])],
                [("id", "ID", ""), ("dp", "Nombre departamento", "link"), ("maildp", "Correo", "")]),
    "zonas": ("Lista Ubicaciones", "zonas", [("Ubicación", [Campo("zona", "Ubicación", requerido=True)])],
              [("id", "ID", ""), ("zona", "Ubicación", "link"), ("activos", "Activos", "badge"), ("suspendidos", "Suspendidos", "")]),
    "mensajes-factura": ("Mensajes en factura", "notificaciones_factura", None, None),
    "campos": ("Campos personalizados", "campos_personalizados", None, None),
}


def _tabla(slug):
    titulo, tabla, grupos, cols = TABLAS[slug]

    @r.get(f"/ajustes/{slug}")
    def _lista(request: Request):
        if slug == "zonas":
            lista = filas("SELECT z.id, z.zona, SUM(u.estado='ACTIVO') activos, SUM(u.estado='SUSPENDIDO') suspendidos "
                          "FROM zonas z LEFT JOIN tblavisouser a ON a.zona=z.id LEFT JOIN usuarios u ON u.id=a.cliente "
                          "GROUP BY z.id ORDER BY z.id")
            for x in lista:
                x["activos"], x["suspendidos"] = int(x["activos"] or 0), int(x["suspendidos"] or 0)
        else:
            lista = filas(f"SELECT * FROM {tabla} ORDER BY 1 LIMIT 500")
        columnas = cols or [(k, k.replace("_", " ").capitalize(), "") for k in (lista[0].keys() if lista else ["id"])][:8]
        return _pagina(request, "lista.html", titulo=titulo, pk="id", filas=lista, columnas=columnas,
                       url_nuevo=f"/ajustes/{slug}/nuevo" if grupos else None,
                       url_editar=f"/ajustes/{slug}/{{id}}" if grupos else None,
                       url_eliminar=f"/ajustes/{slug}/{{id}}/eliminar" if grupos else None)

    if not grupos:
        return

    @r.get(f"/ajustes/{slug}/{{iid:int}}")
    @r.get(f"/ajustes/{slug}/nuevo")
    def _form(request: Request, iid: int = 0):
        v = fila(f"SELECT * FROM {tabla} WHERE id=:i", i=iid) if iid else {}
        return _pagina(request, "form.html", titulo=titulo, grupos=grupos, valores=v, volver=f"/ajustes/{slug}")

    @r.post(f"/ajustes/{slug}/{{iid:int}}")
    @r.post(f"/ajustes/{slug}/nuevo")
    async def _guardar(request: Request, iid: int = 0):
        try:
            datos = crud.valores_form(_todos(grupos), await request.form())
            if slug == "tickets" and not iid:
                datos.setdefault("asuntos", "")
            crud.guardar(tabla, "id", iid, datos)
        except Exception as e:  # noqa: BLE001
            return _ir(f"/ajustes/{slug}/{iid or 'nuevo'}", error=str(e))
        return _ir(f"/ajustes/{slug}", ok="Guardado")

    @r.post(f"/ajustes/{slug}/{{iid:int}}/eliminar")
    def _eliminar(iid: int):
        if slug == "zonas" and valor("SELECT COUNT(*) FROM tblavisouser WHERE zona=:i", i=iid):
            return _ir("/ajustes/zonas", error="No se puede eliminar: hay clientes en esta ubicación")
        crud.eliminar(tabla, "id", iid)
        return _ir(f"/ajustes/{slug}", ok="Eliminado")


for _s in TABLAS:
    _tabla(_s)


# ---------------------------------------------------------------- Mensajería (proveedores SMS)
@r.get("/ajustes/sms")
def sms(request: Request):
    lista = filas("SELECT id, proveedor, state, metodo, limite, url FROM smsconfig ORDER BY id")
    for x in lista:
        x["estado"] = "ACTIVO" if x["state"] == "on" else ""
        x["estado_color"] = "#00acac"
    return _pagina(request, "lista.html", titulo="Mensajeria (proveedores SMS / WhatsApp)", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("proveedor", "Proveedor", "link"), ("metodo", "Método", ""),
                             ("limite", "Caracteres", ""), ("url", "URL", ""), ("estado", "Estado", "lbl")],
                   url_editar="/ajustes/sms/{id}")


CAMPOS_SMS = [("Proveedor", [Campo("proveedor", "Proveedor", "solo"), Campo("url", "URL API"), Campo("userapi", "Usuario API"),
                             Campo("contrasenaapi", "Contraseña / token", "clave"),
                             Campo("metodo", "Método", "select", [("GET", "GET"), ("POST", "POST")]),
                             Campo("limite", "Límite de caracteres", "numero"),
                             Campo("state", "Activo", "select", [("on", "SI"), ("", "NO")])])]


@r.get("/ajustes/sms/{iid:int}")
def sms_form(request: Request, iid: int):
    return _pagina(request, "form.html", titulo="Proveedor de mensajería", grupos=CAMPOS_SMS,
                   valores=fila("SELECT * FROM smsconfig WHERE id=:i", i=iid) or {}, volver="/ajustes/sms")


@r.post("/ajustes/sms/{iid:int}")
async def sms_guardar(request: Request, iid: int):
    campos = [c for c in _todos(CAMPOS_SMS) if c.tipo != "solo"]
    datos = crud.valores_form(campos, await request.form())
    if datos.get("state") == "on":
        with engine.begin() as c:
            c.execute(text("UPDATE smsconfig SET state='' WHERE id<>:i"), {"i": iid})
    crud.guardar("smsconfig", "id", iid, datos)
    return _ir("/ajustes/sms", ok="Proveedor guardado")


# ---------------------------------------------------------------- Plantillas de configuración y cambios masivos
OPC_CONFIG = [
    Campo("tipopago", "Tipo", "select", [("0", "Prepago (Adelantado)"), ("1", "Postpago (Vencido)")]),
    Campo("diapago", "Día pago", "select", [(str(i), f"{i:02d}") for i in range(1, 29)]),
    Campo("diafactura", "Crear Factura", "select", [("0", "Desactivado")] + DIAS[1:]),
    Campo("impuesto", "Tipo impuesto", "select", [("NO", "Impuestos incluido"), ("SI", "Mas Impuestos"), ("", "Ninguno")]),
    Campo("corteautomatico", "Días de gracia", "select", [(str(i), f"{i} Días") for i in range(0, 16)]),
    Campo("meses", "Aplicar Corte", "select", [("0", "Desactivado")] + [(str(i), f"{i} Mes(es) vencido(s)") for i in range(1, 7)]),
    Campo("mora", "Aplicar Mora", "select", [("", "NO aplicar mora"), ("on", "SI aplicar mora")]),
    Campo("reconexion", "Aplicar Reconexión", "select", [("", "NO cobrar reconexión"), ("on", "SI cobrar reconexión")]),
    Campo("tipoaviso", "Aviso nueva factura", "select", [("0", "Desactivado"), ("1", "Correo"), ("2", "SMS"), ("3", "Telegram"), ("4", "Correo + Telegram"), ("5", "Correo + SMS"), ("6", "Telegram + SMS")]),
    Campo("tiporecordatorio", "Recordatorios de pago", "select", [("0", "Desactivado"), ("1", "Correo"), ("2", "SMS"), ("3", "Telegram"), ("4", "Correo + Telegram"), ("5", "Correo + SMS"), ("6", "Telegram + SMS")]),
    Campo("avisosms", "Recordatorio #1", "select", [("0", "Desactivado")] + [(f"-{i}", f"{i} Días antes") for i in range(1, 11)] + [("1", "1 Día después")]),
    Campo("avisosms2", "Recordatorio #2", "select", [("0", "Desactivado")] + [(f"-{i}", f"{i} Días antes") for i in range(1, 11)] + [("1", "1 Día después")]),
]


@r.get("/ajustes/plantillas")
def plantillas(request: Request):
    lista = filas("SELECT id, nombre FROM predeterminado ORDER BY id")
    return _pagina(request, "lista.html", titulo="Plantillas de configuración", pk="id", filas=lista,
                   columnas=[("id", "ID", ""), ("nombre", "Nombre", "")],
                   nota="Son las plantillas que se aplican al crear un cliente nuevo. Para cambiar la configuración "
                        "de cobro de muchos clientes a la vez usa <a href='/ajustes/masivos'>Cambios Masivos</a>.")


@r.get("/ajustes/masivos")
def masivos(request: Request):
    pops = [("", "Cualquiera")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    planes = [("", "Cualquiera")] + [(str(x["id"]), x["plan"]) for x in filas("SELECT id, plan FROM perfiles ORDER BY id")]
    zonas = [("", "Cualquiera")] + [(str(x["id"]), x["zona"]) for x in filas("SELECT id, zona FROM zonas ORDER BY id")]
    filtros = [Campo("f_nodo", "Router", "select", pops), Campo("f_perfil", "Plan", "select", planes),
               Campo("f_estado", "Estado", "select", [("", "Cualquiera"), ("ACTIVO", "ACTIVO"), ("SUSPENDIDO", "SUSPENDIDO"), ("RETIRADO", "RETIRADO")]),
               Campo("f_zona", "Ubicación", "select", zonas)]
    cambios = [Campo(c.nombre, c.etiqueta, "select", [("__", "— no cambiar —")] + c.opciones) for c in OPC_CONFIG]
    return _pagina(request, "form.html", titulo="Cambios masivos", grupos=[("Aplicar a los clientes que cumplan", filtros),
                                                                            ("Cambiar", cambios)],
                   valores={c.nombre: "__" for c in cambios}, volver="/ajustes",
                   nota="Se aplica sobre la configuración de cobro de cada cliente. Primero verás cuántos clientes se afectan.")


def _filtro_masivo(form):
    cond, p = ["1=1"], {}
    if form.get("f_estado"):
        cond.append("u.estado=:e"); p["e"] = form["f_estado"]
    if form.get("f_zona"):
        cond.append("a.zona=:z"); p["z"] = form["f_zona"]
    if form.get("f_nodo"):
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.nodo=:n)"); p["n"] = form["f_nodo"]
    if form.get("f_perfil"):
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.idperfil=:pf)"); p["pf"] = form["f_perfil"]
    return " AND ".join(cond), p


@r.post("/ajustes/masivos")
async def masivos_aplicar(request: Request):
    form = dict(await request.form())
    cambios = {c.nombre: form[c.nombre] for c in OPC_CONFIG if form.get(c.nombre, "__") != "__"}
    if not cambios:
        return _ir("/ajustes/masivos", error="No elegiste ningún cambio")
    where, p = _filtro_masivo(form)
    n = valor(f"SELECT COUNT(*) FROM tblavisouser a JOIN usuarios u ON u.id=a.cliente WHERE {where}", **p)
    if form.get("confirmar") != "1":
        ocultos = "".join(f'<input type="hidden" name="{k}" value="{v}">' for k, v in form.items())
        resumen = ", ".join(f"{k} → {v}" for k, v in cambios.items())
        html = (f'<form method="post">{ocultos}<input type="hidden" name="confirmar" value="1">'
                f'<p>Se cambiará <b>{resumen}</b> en <b>{n}</b> clientes.</p>'
                f'<button class="btn prim">Aplicar cambios</button> <a class="btn" href="/ajustes/masivos">Cancelar</a></form>')
        return _pagina(request, "lista.html", titulo="Confirmar cambios masivos", pk="x", filas=[], columnas=[], pie=html)
    sets = ", ".join(f"a.`{k}`=:c_{k}" for k in cambios)
    with engine.begin() as c:
        c.execute(text(f"UPDATE tblavisouser a JOIN usuarios u ON u.id=a.cliente SET {sets} WHERE {where}"),
                  {**p, **{f"c_{k}": v for k, v in cambios.items()}})
    return _ir("/ajustes/masivos", ok=f"Cambios aplicados a {n} clientes")


# ---------------------------------------------------------------- Base de datos, logs, sistema, servidor, freeradius
@r.get("/ajustes/base-datos")
def base_datos(request: Request):
    lista = filas("SELECT table_name tabla, table_rows filas_n, ROUND((data_length+index_length)/1048576,1) mb "
                  "FROM information_schema.tables WHERE table_schema=DATABASE() ORDER BY (data_length+index_length) DESC")
    total = sum(float(x["mb"] or 0) for x in lista)
    return _pagina(request, "lista.html", titulo=f"Tablas Base de datos · Tamaño {total:.1f} MB", pk="tabla", filas=lista,
                   columnas=[("tabla", "Nombre de la tabla", ""), ("filas_n", "Filas", "num"), ("mb", "Tamaño MB", "num")])


@r.get("/ajustes/logs")
def logs(request: Request, desde: str = "", hasta: str = "", q: str = ""):
    cond, p = ["1=1"], {}
    if desde:
        cond.append("l.fechalog >= :d"); p["d"] = desde
    if hasta:
        cond.append("l.fechalog < DATE_ADD(:h, INTERVAL 1 DAY)"); p["h"] = hasta
    if q:
        cond.append("l.log LIKE :q"); p["q"] = f"%{q}%"
    lista = filas(f"SELECT l.id, l.fechalog, u.nombre cliente, l.log, g.username operador FROM logsistema l "
                  f"LEFT JOIN usuarios u ON u.id=l.idcliente LEFT JOIN login g ON g.id=l.operador "
                  f"WHERE {' AND '.join(cond)} ORDER BY l.id DESC LIMIT 300", **p)
    filtros = (f'<input class="f" type="date" name="desde" value="{desde}"><input class="f" type="date" name="hasta" value="{hasta}">'
               f'<input class="f" name="q" value="{q}" placeholder="Buscar en el detalle...">')
    return _pagina(request, "lista.html", titulo="Logs del sistema", pk="id", filas=lista, filtros=filtros,
                   columnas=[("fechalog", "Fecha", ""), ("cliente", "Cliente", ""), ("log", "Detalle", ""), ("operador", "Operador", "")])


@r.get("/ajustes/sistema")
def sistema(request: Request):
    lista = [{"id": 1, "que": "Log de conexión de clientes (online/offline)", "n": valor("SELECT COUNT(*) FROM radacct")},
             {"id": 2, "que": "Correos guardados", "n": valor("SELECT COUNT(*) FROM mail")},
             {"id": 3, "que": "Log del sistema", "n": valor("SELECT COUNT(*) FROM logsistema")},
             {"id": 4, "que": "SMS enviados", "n": valor("SELECT COUNT(*) FROM smsmensajes")}]
    return _pagina(request, "lista.html", titulo="Sistema · mantenimiento", pk="id", filas=lista,
                   columnas=[("que", "Registros", ""), ("n", "Total", "num")],
                   nota="La purga de registros se habilitará junto con las copias de seguridad automáticas del servidor nuevo.")


@r.get("/ajustes/servidor")
def servidor(request: Request):
    import platform
    lista = [{"k": "Base de datos", "v": valor("SELECT VERSION()")},
             {"k": "Tamaño base de datos", "v": f"{valor('SELECT ROUND(SUM(data_length+index_length)/1048576,1) FROM information_schema.tables WHERE table_schema=DATABASE()')} MB"},
             {"k": "Python", "v": platform.python_version()}, {"k": "Sistema", "v": platform.platform()},
             {"k": "Hora del servidor", "v": valor("SELECT NOW()")}]
    return _pagina(request, "lista.html", titulo="Servidor", pk="k", filas=lista, columnas=[("k", "Dato", ""), ("v", "Valor", "")])


@r.get("/ajustes/freeradius")
def freeradius(request: Request):
    lista = filas("SELECT id, authdate, username, reply FROM radpostauth ORDER BY id DESC LIMIT 200")
    return _pagina(request, "lista.html", titulo="Servidor Freeradius · intentos de autenticación", pk="id", filas=lista,
                   columnas=[("authdate", "Fecha", ""), ("username", "Usuario", ""), ("reply", "Respuesta", "")],
                   nota="Se llenará cuando empiece la migración controlada de PPPoE a RADIUS.")
