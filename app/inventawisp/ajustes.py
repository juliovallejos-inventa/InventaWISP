"""Ajustes: mismos apartados que MikroWISP. Guardan en tblconfiguration y tablas propias de
MikroWISP (en la copia de la base). Las credenciales nunca se muestran: si un campo de clave
se deja vacío, se conserva la guardada.
"""
from urllib.parse import quote

import bcrypt
import json
import threading
from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import text

from . import crud, mensajes_factura, permisos, roles_permisos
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
    ("aspecto", "fa-solid fa-palette", "Aspecto de usuarios", "/ajustes/aspecto-usuarios"),
    ("correo", "fa-regular fa-envelope", "Servidor de correo", "/ajustes/correo"),
    ("facturacion", "fa-solid fa-file-invoice-dollar", "Facturación", "/ajustes/facturacion"),
    ("fe", "fa-solid fa-receipt", "Facturación Electrónica", "/ajustes/facturacion-electronica"),
    ("pasarela", "fa-regular fa-credit-card", "Pasarelas de pago", "/ajustes/pasarelas-online"),
    ("plantillas", "fa-regular fa-file-code", "Editor plantillas", "/ajustes/plantillas-formatos"),
    ("portal", "fa-solid fa-globe", "Portal cliente", "/ajustes/portal"),
    ("tickets", "fa-regular fa-life-ring", "Tickets", "/ajustes/tickets"),
    ("zendesk", "fa-solid fa-headset", "Zendesk Support", None),
    ("importar", "fa-solid fa-file-import", "Importar clientes", "/ajustes/importar"),
    ("masivos", "fa-solid fa-layer-group", "Cambios Masivos", "/ajustes/masivos"),
    ("predeterminado", "fa-solid fa-sliders", "Plantillas Configuración", "/ajustes/plantillas"),
    ("notificafactura", "fa-regular fa-message", "Mensajes Facturas", "/ajustes/mensajes-factura"),
    ("zonas", "fa-solid fa-location-dot", "Ubicaciones", "/ajustes/zonas"),
    ("personalizados", "fa-solid fa-list-check", "Campos personalizados", "/ajustes/campos"),
    ("sms", "fa-regular fa-comments", "Mensajeria", "/ajustes/sms"),
    ("mensajescfg", "fa-solid fa-bell", "Configuración de mensajes", "/mensajeria/configuracion"),
    ("alertasventas", "fa-brands fa-telegram", "Alertas ventas", "/ajustes/alertas-ventas"),
    ("cloud", "fa-solid fa-cloud", "Cloud", "/ajustes/cloud"),
    ("google", "fa-brands fa-google", "Google", "/ajustes/google"),
    ("database", "fa-solid fa-database", "Base de datos", "/ajustes/base-datos"),
    ("crontab", "fa-regular fa-clock", "Crontab", "/ajustes/crontab"),
    ("automatico", "fa-solid fa-robot", "Facturación automática", "/ajustes/facturacion-automatica"),
    ("logs", "fa-solid fa-clipboard-list", "Logs", "/ajustes/logs"),
    ("sistema", "fa-solid fa-broom", "Sistema", "/ajustes/sistema"),
    ("server", "fa-solid fa-server", "Servidor", "/ajustes/servidor"),
    ("freeradius", "fa-solid fa-tower-broadcast", "Freeradius", "/ajustes/freeradius"),
    ("actualizar", "fa-solid fa-cloud-arrow-up", "Actualizar sistema", "/ajustes/actualizar"),
]

# Julio 21/12: la pantalla de Ajustes va agrupada por uso
GRUPOS = [
    ("Empresa y usuarios", ["general", "operadores", "aspecto"]),
    ("Facturación y cobros", ["facturacion", "automatico", "fe", "pasarela"]),
    ("Clientes y atención", ["masivos", "importar", "predeterminado", "zonas", "personalizados", "portal", "tickets", "zendesk"]),
    ("Mensajes y avisos", ["sms", "mensajescfg", "correo", "notificafactura", "plantillas", "alertasventas"]),
    ("Sistema y conexiones", ["server", "sistema", "database", "cloud", "google", "freeradius", "crontab", "logs", "actualizar"]),
]

# rutas que pertenecen a una sección pero no cuelgan de su dirección, y pantallas intermedias con enlace propio
_ALIAS = {"/ajustes/pasarelas": "pasarela", "/ajustes/plantillas-modernas": "plantillas", "/ajustes/plantillas-copias": "plantillas"}
_INTERMEDIAS = {"/ajustes/operadores/roles": "Roles y permisos", "/ajustes/pasarelas": "Pasarelas manuales"}


def navegacion(request, nombre: str, ctx: dict) -> dict | None:
    """Barra «Inicio / Ajustes / Sección / Pantalla» de TODAS las pantallas de Ajustes (Julio 21/12). La pone base.html sola,
    así una pantalla nueva ya nace con ella. Devuelve título, pasos [(texto, url)] y a dónde regresa la flecha."""
    from . import acceso
    ruta = request.url.path.rstrip("/")
    if not (ruta.startswith("/ajustes") or any(u and ruta == u for _, _, _, u in SECCIONES)) or request.query_params.get("modal") == "1":
        return None
    dentro = lambda u: ruta == u or ruta.startswith(u + "/")  # noqa: E731
    pasos = [("Inicio", "/")]
    if ruta == "/ajustes":
        return {"titulo": "Ajustes", "pasos": pasos + [("Ajustes", "")], "atras": "/"}
    cand = [(len(u), n, u) for _, _, n, u in SECCIONES if u and dentro(u)]
    for a, clave in _ALIAS.items():
        if dentro(a):
            cand += [(len(a), n, u) for k, _, n, u in SECCIONES if k == clave]
    pasos.append(("Ajustes", "/ajustes"))
    titulo = str(ctx.get("titulo") or "")
    if cand:
        _, n, u = max(cand)
        pasos.append((n, u))
        for i, t in _INTERMEDIAS.items():
            if dentro(i):
                pasos.append((t, i))
        if pasos[-1][1] != ruta:
            pasos.append((titulo or "Detalle", ruta))
        titulo = (titulo if nombre == "paneles.html" else "") or pasos[-1][0]
    else:
        pasos.append((titulo or "Detalle", ruta))
    pasos = [(t, "" if j == len(pasos) - 1 else u if acceso.puede(request.state.op, "GET", u) else "") for j, (t, u) in enumerate(pasos)]
    return {"titulo": titulo or pasos[-1][0], "pasos": pasos, "atras": next((u for _, u in reversed(pasos) if u), "/")}


def _pagina(request, nombre, **ctx):
    from .main import pagina
    return pagina(request, nombre, ok=request.query_params.get("ok", ""),
                  error=request.query_params.get("error", ""), **ctx)


def _ir(url, ok="", error=""):
    sep = "&" if "?" in url else "?"
    q = (sep + "ok=" + quote(ok)) if ok else ((sep + "error=" + quote(error)) if error else "")
    return RedirectResponse(url + q, status_code=303)


def _todos(grupos):
    return [c for _, cs in grupos for c in cs]


@r.get("/ajustes")
def inicio(request: Request):
    def tile(i, n, u):
        return (f'<a href="{u}" class="aj-c"><i class="{i}"></i><span>{n}</span></a>' if u else
                f'<span class="aj-c off" title="Inventa no lo usa"><i class="{i}"></i><span>{n}</span></span>')
    por = {k: (i, n, u) for k, i, n, u in SECCIONES}
    grupos = [(t, [k for k in ks if k in por]) for t, ks in GRUPOS]
    otros = [k for k in por if not any(k in ks for _, ks in grupos)]  # uno nuevo sin grupo nunca queda escondido
    if otros:
        grupos.append(("Otros", otros))
    cuerpo = "".join(f'<section class="aj-g"><h3>{t}</h3><div class="aj-grid">{"".join(tile(*por[k]) for k in ks)}</div></section>' for t, ks in grupos if ks)
    # Julio 21/12: varios grupos en la misma línea; el círculo se ajusta al ancho para que quepan (3 filas en pantalla grande)
    html = ('<style>.aj-w{container-type:inline-size}.aj-f{--t:clamp(108px,calc((100cqw - 97px)/9),124px);display:flex;flex-wrap:wrap;gap:18px 36px}'
            '.aj-g{max-width:100%}.aj-g h3{font-size:15px;font-weight:600;color:inherit;margin:0 0 10px;padding-bottom:6px;'
            'border-bottom:1px solid var(--borde)}.aj-grid{display:flex;flex-wrap:wrap;gap:12px}'
            '@container (min-width:1380px){.aj-f{--t:min(136px,calc((100cqw - 150px)/11))}.aj-g:nth-child(2){order:2}.aj-g:nth-child(3){order:1}.aj-g:nth-child(n+4){order:3}}'
            '.aj-c{width:var(--t);height:var(--t);box-sizing:border-box;border-radius:50%;background:#fff;display:flex;flex-direction:column;align-items:center;'
            'justify-content:center;gap:8px;color:#1c2737;text-align:center;font-size:13px;font-weight:500;line-height:1.25;padding:0 9px;'
            'box-shadow:0 1px 2px rgba(0,0,0,.05)}.aj-c i{font-size:34px;color:#1c2737}a.aj-c:hover{text-decoration:none;'
            'box-shadow:0 0 0 3px #2f6fd6}.aj-c.off{opacity:.35}</style><div class="aj-w"><div class="aj-f">' + cuerpo + '</div></div>')
    # con pagina() para que lleve el tema del usuario (antes salía siempre en Clásico) y las reglas de permisos
    return _pagina(request, "vacio.html", html=html, titulo="Ajustes")


# ---------------------------------------------------------------- páginas de paneles (igual que MikroWISP)
# Cada panel tiene su propio "Guardar cambios" y solo guarda sus campos.
SW = "switch"
ZONAS_H = [(z, z) for z in (Path(__file__).parent / "zonas_horarias.txt").read_text().split()]
PAGINAS = {
    "general": ("Ajustes generales", "General", [
        ("Datos de la empresa", [Campo("nombre_empresa", "Empresa", requerido=True), Campo("direccion_empresa", "Dirección"),
                                 Campo("telefono_empresa", "Teléfonos"),
                                 Campo("ruc_empresa", "Identificación", ayuda="RUC,CUIT,NIT,SAT,RUT,RTN")]),
        ("Configuración básica", [Campo("zona_horaria", "Zona Horaria", "select", ZONAS_H),
                                  Campo("correo_backup", "Email backup", "correo"), Campo("correo_soporte", "Email Soporte", "correo"),
                                  Campo("correo_factura", "Email Facturación", "correo", ayuda="* Email remitente"),
                                  Campo("validate_cedula", "Validar Cédula/DNI/Rut/Cuit", SW)]),
        ("Notificaciones del sistema", [Campo("correo_notificacion", "Correo Emisor/Router Caído", "tags", ayuda="Puede indicar varios correos"),
                                        Campo("sms_numero", "Nº móvil Emisor/Router Caído", "tags", ayuda="Puede indicar varios números"),
                                        Campo("correo_reporte", "Correo reporte pago", "tags", ayuda="Puede indicar varios correos")]),
        ("Validación DNI / RUC (Reniec / Sunat)", [
            Campo("docid_proveedor", "Proveedor", "select", [("decolecta", "Decolecta (antes apis.net.pe)"), ("apisperu", "APIsPERU (apisperu.com)")],
                  ayuda="Botón 🔍 de Nº Identificación en Nuevo cliente"),
            Campo("docid_token", "Token API", "clave", ayuda="Regístrate gratis en el proveedor y pega aquí tu token")]),
        ("Direcciones de internet (enlaces)", [
            Campo("sistema_url", "URL del sistema", placeholder="https://wisp.inventa.pe",
                  ayuda="Dirección con la que se entra a Inventa ISP desde internet. Se usa en los enlaces de los correos (recuperar contraseña, avisos al personal)."),
            Campo("url_portal", "URL Portal cliente", placeholder="https://portal.inventa.pe",
                  ayuda="La misma de Ajustes › Portal cliente: se usa en los correos, SMS y recibos que llevan al portal del cliente.")]),
        ("Tema del sistema", [Campo("sistema_tema", "Tema por defecto", "select",
                                    [("clasico", "Clásico (el de siempre)"), ("moderno", "Moderno"), ("inventa", "Inventa (colores de la marca)"), ("tabler", "Tabler (limpio, tarjetas y tipografía Inter)"), ("corporativo", "Corporativo (sobrio, estilo ERP; también cambia el login)")],
                                    ayuda="El que ven los usuarios que no eligieron uno propio. Cada usuario puede cambiarlo en Mi perfil › Tema")]),
        ("Pantalla de ingreso (login)", [
            Campo("login_saludo", "Saludo", placeholder="BIENVENIDO A"),
            Campo("login_titulo", "Título", placeholder="INVENTA", ayuda="Título grande del panel azul del login"),
            Campo("login_texto", "Texto", "area", placeholder="Inventa ISP · Gestión de clientes, red y facturación de Inventa Telecom. Fibra e internet inalámbrico en un solo lugar."),
            Campo("login_etiquetas", "Etiquetas (slogans)", "tags", placeholder="Clientes, Red, Facturación",
                  ayuda="Las etiquetas redondas bajo el texto del panel azul. Separa cada una con coma"),
            Campo("login_subtitulo", "Texto bajo el logo", placeholder="Ingresa con tu usuario del sistema para gestionar clientes, red y facturación.")]),
        ("Logo (.png)", [Campo("logo_principal", "Subir Logo principal", "archivo", placeholder="image/png,image/jpeg",
                                ayuda="Se muestra arriba a la izquierda del sistema"),
                         Campo("logo_factura", "Subir Logo Facturas & Recibo", "archivo", placeholder="image/png,image/jpeg",
                               ayuda="Se usa en facturas, recibos y contratos")]),
    ]),
    "correo": ("Configuración correo", "Servidor de correo", [
        ("Envío de correos", [
            Campo("correo_envio_real", "Enviar correos a los clientes", "select", [("no", "NO (solo se guardan en la cola)"), ("si", "SI, enviar de verdad")],
                  ayuda="Al encenderlo solo salen los correos nuevos; los que ya estaban pendientes no se envían.")]),
        ("Datos del servidor correo", [
            Campo("correo_autentificacion", "Tipo de autenticación", "select", [("0", "Usuario y Contraseña"), ("1", "OAuth2 Google Gmail")]),
            Campo("correo_host", "Host/servidor"), Campo("correo_secure", "Seguridad", "select", [("ssl", "SSL"), ("tls", "TLS"), ("libre", "NINGUNO")]),
            Campo("correo_user", "Usuario/Correo"),
            Campo("oauth_id", "ID Cliente", ayuda="Solo para OAuth2 Google Gmail"), Campo("oauth_secret", "Secret Cliente", "clave", ayuda="Solo para OAuth2 Google Gmail"),
            Campo("oauth_token", "Refresh token", "clave", ayuda="Solo para OAuth2 Google Gmail"),
            Campo("correo_pass", "Contraseña", "clave"), Campo("correo_port", "Puerto"),
            Campo("correo_aun", "Autentificación", "select", [("true", "SI"), ("false", "NO")]),
            Campo("limite_mail", "Límite de envío", "select", [("libre", "Sin Límites"), ("dia", "Límite por día"), ("hora", "Límite por hora"), ("minuto", "Límite por Minuto")]),
            Campo("valor_limite_mail", "Límite de correos", "numero"), Campo("url_logo", "Logo correo"),
            Campo("correo_firma", "FIRMA CORREO", "html")]),
    ]),
    "facturacion": ("Facturación", "Facturación", [
        ("Moneda", [Campo("moneda_letra", "Moneda Letras"), Campo("moneda_unidad", "Moneda unidad"),
                    Campo("currency", "Formato moneda", "select", [("PEN", "Peru, Sol ( S/. 1,000.00)"), ("USD", "Dólar ( $ 1,000.00)")])]),
        ("General", [Campo("nfacturalegal", "Nº Fiscal", "numero"),
                     Campo("optlegal", "Insertar Nº Fiscal", "radio", [("1", "Al crear factura"), ("2", "Al pagar"), ("3", "Número libre y Al pagar")]),
                     Campo("reconexion_cliente", "Reconexión", "numero"),
                     Campo("tipo_reconexion", "Aplicar reconexión", "radio", [("1", "Al suspender"), ("2", "Próxima factura")]),
                     Campo("reconexion_texto", "Texto Reconexión"), Campo("mora_cliente", "Mora", "numero"), Campo("mora_texto", "Texto mora"),
                     Campo("impuesto911", "Otro Impuesto", "numero", ayuda="Para mostrarlo en la factura agrega la variable en la plantilla"),
                     Campo("no_activa_deuda", "No Activar con Deuda", SW), Campo("pdf_generado", "Fecha & Hora PDF", SW),
                     Campo("send_pagado", "Enviar Factura pagada", SW), Campo("send_recibo", "Enviar recibo pagada", SW),
                     Campo("valida_pago", "Validar pago", SW), Campo("facturacontinua", "Facturar Suspendidos", SW),
                     Campo("sms_suspendido", "SMS al suspender", SW), Campo("sms_alpagar", "SMS al Pagar factura", SW),
                     Campo("send_bienvenida", "SMS de Bienvenida", SW), Campo("update_alpagar", "Cambiar día de pago al pagar factura", SW)]),
    ]),
    "portal": ("Portal cliente", "Portal cliente", [
        ("Datos del portal", [Campo("portal_tema", "Tema del portal", "select", [("moderno", "Moderno (como los recibos modernos)"), ("espacial", "Espacial (morado)")]),
                              Campo("url_portal", "URL Portal"), Campo("titulo_portal", "Título Portal"),
                              Campo("urltest", "Url test velocidad"), Campo("pestana", "Título \"Menú personalizado\"")]),
        ("Opciones disponibles", [Campo(f"portal_{k}", t, SW) for k, t in [
            ("comprobantes", "Mostrar \"Mis comprobantes\""), ("soporte", "Mostrar \"Soporte técnico\""), ("documentos", "Mostrar \"Mis documentos\""),
            ("reporte", "Mostrar \"Informar pago\""), ("velocidad", "Mostrar \"Test velocidad\""), ("trafico", "Mostrar \"Tráfico actual\""),
            ("notificaciones", "Mostrar \"Notificaciones\""), ("banner", "Mostrar \"Banner de Publicidad\""), ("personalizado", "Mostrar \"Menú Personalizado\""),
            ("autologin", "Permitir Autologin"), ("password", "Permitir cambiar contraseña"), ("datos", "Permitir Actualizar datos"),
            ("widget_trafico", "Mostrar estadísticas de tráfico")]]),
        ("Contenido \"Menú personalizado\"", [Campo("html_personalizado", "Contenido HTML", "area")]),
    ]),
    "google": ("Google", "Google", [
        ("Claves Google", [Campo("keyapigoogle", "Clave API google (Maps & street view)", "clave"), Campo("recapcha_web", "Clave Sitio WEB"),
                           Campo("recapcha_secreta", "Clave Secreta", "clave", ayuda="* Obligatorio para el portal del cliente")]),
    ]),
    "crontab": ("Crontab", "Crontab", [
        ("Notificaciones", [Campo("cron_pago1", "Recordatorio de pago #1", "hora"), Campo("cron_pago2", "Recordatorio de pago #2", "hora"),
                            Campo("cron_pago3", "Recordatorio de pago #3", "hora"), Campo("cron_pantalla", "Aviso en pantalla", "hora")]),
        ("Facturación & Corte", [Campo("cron_corte", "Aplicar corte", "hora"), Campo("cron_factura", "Crear Facturas/Aplicar mora", "hora"),
                                 Campo("cron_backup", "Backup", "hora")]),
    ]),
}
PROPIOS = ("portal_", "docid_", "login_", "sistema_")  # ajustes propios de Inventa ISP (tabla iw_ajustes, no tblconfiguration)
PORTAL_DEFECTO = {"sistema_tema": "clasico", "portal_comprobantes": "on", "portal_documentos": "on", "portal_reporte": "on", "portal_notificaciones": "on",
                  "portal_autologin": "on", "portal_widget_trafico": "on", "portal_tema": "moderno"}


def _valores_pagina(slug):
    claves = [c.nombre for _, cs in PAGINAS[slug][2] for c in cs]
    v = crud.ajustes_leer([k for k in claves if not k.startswith(PROPIOS)])
    port = {r_["clave"]: r_["valor"] for r_ in filas("SELECT clave, valor FROM iw_ajustes WHERE clave LIKE 'portal_%' OR clave LIKE 'docid_%' OR clave LIKE 'login\\_%' OR clave LIKE 'sistema\\_%'")}
    for k in claves:
        if k.startswith(PROPIOS):
            v[k] = port.get(k, PORTAL_DEFECTO.get(k, ""))
    return v


def _pagina_paneles(slug):
    @r.get(f"/ajustes/{slug}")
    def _ver(request: Request):
        titulo, miga, paneles = PAGINAS[slug]
        fiscal = None
        if slug == "facturacion":  # control del Nº fiscal para el día de la migración
            ult = valor("SELECT MAX(legal) FROM facturas") or 0
            sig = int(valor("SELECT value FROM tblconfiguration WHERE setting='nfacturalegal'") or 0)
            fiscal = {"ultimo": int(ult), "siguiente": sig, "ok": sig == int(ult) + 1}
        return _pagina(request, "paneles.html", titulo=titulo, miga=miga, paneles=paneles, valores=_valores_pagina(slug), slug=slug,
                       fiscal=fiscal)

    @r.post(f"/ajustes/{slug}")
    async def _guardar(request: Request):
        form = await request.form()
        titulo, _, paneles = PAGINAS[slug]
        try:
            idx = int(form.get("__panel", "-1"))
            campos = paneles[idx][1]
            datos = {}
            for c in campos:
                if c.tipo == "archivo":
                    up = form.get(c.nombre)
                    if up is not None and getattr(up, "filename", ""):
                        import os as _os
                        _os.makedirs("/archivos/logos", exist_ok=True)
                        with open(f"/archivos/logos/{c.nombre.split('_')[1]}.png", "wb") as fh:
                            fh.write(await up.read())
                    continue
                if c.tipo == SW:
                    datos[c.nombre] = "on" if form.get(c.nombre) else ""
                else:
                    datos.update(crud.valores_form([c], form))
            normales = {k: v for k, v in datos.items() if not k.startswith(PROPIOS)}
            crud.ajustes_guardar(normales)
            with engine.begin() as cx:
                for k, v in datos.items():
                    if k.startswith(PROPIOS):
                        cx.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES (:k, :v)"), {"k": k, "v": v})
        except Exception as e:  # noqa: BLE001
            return _ir(f"/ajustes/{slug}", error=str(e))
        return _ir(f"/ajustes/{slug}", ok=f"{paneles[idx][0]}: cambios guardados")


for _c in PAGINAS:
    _pagina_paneles(_c)


# ---------------------------------------------------------------- Gestión personal
def _campos_op():
    pops = [("%%", "Todos los Routers")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    return [("Datos del operador", [Campo("nombre", "Nombre", requerido=True), Campo("username", "Usuario", requerido=True),
                                    Campo("correo", "Email", "correo"), Campo("movil", "Télefono móvil"),
                                    Campo("nodo", "Permisos Router", "select", pops),
                                    Campo("privilege", "Tipo de Operador", "select", ROLES),
                                    Campo("estado", "Estado", "select", [("1", "Habilitado"), ("0", "Deshabilitado")]),
                                    Campo("mail", "Recibir correo soporte", "select", [("", "NO"), ("on", "SI")]),
                                    Campo("comision_cobro", "Comisión Cobrador", "numero", ayuda="% de comisión por cobro")]),
            ("Horario acceso", [Campo("dia_acceso", "Días", ayuda="Ej. 1,2,3,4,5,6 (vacío = todos)"),
                                Campo("inicio_acceso", "Desde", ayuda="HH:MM"), Campo("fin_acceso", "Hasta", ayuda="HH:MM")]),
            ("Contraseña", [Campo("clave_nueva", "Contraseña", "clave", ayuda="Déjala vacía para no cambiarla"),
                            Campo("clave_repite", "Repite contraseña", "clave")])]


@r.get("/ajustes/operadores")
def operadores(request: Request, ver: str = "activos"):
    from . import accesos
    accesos.tablas()
    ver = ver if ver in ("activos", "desactivados", "todos") else "activos"
    cond = {"activos": "l.estado=1", "desactivados": "l.estado<>1", "todos": "1=1"}[ver]
    roles_permisos.tablas()
    lista = filas("SELECT l.id, l.nombre, l.username, l.correo, l.privilege, l.estado, COALESCE(a.dni, '') dni, COALESCE(a.solo_erp, 0) solo_erp, COALESCE(a.perfil, '') perfil, "
                  "COALESCE(rp.nombre, IF(l.id=1, 'Todo (principal)', 'Personalizado')) rol_perm "
                  f"FROM login l LEFT JOIN iw_erp_acceso a ON a.login_id=l.id LEFT JOIN iw_operador_rol orl ON orl.login_id=l.id "
                  f"LEFT JOIN iw_roles_permisos rp ON rp.id=orl.rol_id WHERE {cond} ORDER BY l.id")
    n = {k: valor(f"SELECT COUNT(*) FROM login l WHERE {c}") for k, c in (("activos", "l.estado=1"), ("desactivados", "l.estado<>1"), ("todos", "1=1"))}
    filtros = ('<select class="f" name="ver" onchange="this.form.submit()">' + "".join(
        f'<option value="{k}" {"selected" if k == ver else ""}>{t} ({n[k]})</option>'
        for k, t in (("activos", "Activos"), ("desactivados", "Desactivados"), ("todos", "Todos"))) + "</select>")
    for x in lista:
        x["alcance"] = (dict(accesos.TIPOS_ERP).get(x["perfil"], "Solo ERP") if x["solo_erp"] else "Todo el sistema")
        x["alcance_color"] = "#727cb6" if x["solo_erp"] else "#348fe2"
        x["rol"] = dict(ROLES).get(str(x["privilege"]), str(x["privilege"]))
        x["est"] = "HABILITADO" if int(x["estado"] or 0) == 1 else "DESHABILITADO"
        x["est_color"] = "#00acac" if x["est"] == "HABILITADO" else "#b6c2c9"
    return _pagina(request, "lista.html", titulo="Gestión personal", pk="id", filas=lista, filtros=filtros,
                   pestanas=roles_permisos.PESTANAS, pestana="operadores",
                   columnas=[("id", "ID", ""), ("nombre", "Nombre", "link"), ("username", "Usuario", ""), ("dni", "DNI", ""),
                             ("correo", "Correo", ""), ("rol", "Rol", ""), ("rol_perm", "Rol de permisos", ""), ("alcance", "Tipo ERP / acceso", "lbl"), ("est", "Estado", "lbl")],
                   url_nuevo="/ajustes/operadores/nuevo", url_editar="/ajustes/operadores/{id}", sin_modal_nuevo=True, sin_modal_editar=True,
                   # Un operador creado no se elimina (pedido de Julio, 07/12/2026): solo se activa o desactiva y conserva su historial
                   acciones=[{"post": "/ajustes/operadores/{id}/estado", "titulo": "Activar / desactivar", "icono": "fa-solid fa-power-off",
                              "confirma": "¿Cambiar el estado de este operador? Desactivado no puede entrar al sistema, pero su historial se conserva."}])


@r.get("/ajustes/operadores/{oid:int}")
@r.get("/ajustes/operadores/nuevo")
def operador_form(request: Request, oid: int = 0):
    v = dict(fila("SELECT id, nombre, username, correo, movil, fb, twitter, nodo, privilege, estado, comision_cobro, mail, api, token_api, "
                  "dia_acceso, inicio_acceso, fin_acceso, acceso FROM login WHERE id=:i", i=oid) or {}) if oid else {}
    if not v:
        v = {"estado": 1, "privilege": 1, "nodo": "%%", "acceso": ""}
    routers = [("%%", "Todos los Routers")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    from . import accesos
    from .rrhh import ROLES as ROLES_ERP
    erp = accesos.de_operador(oid)
    return _pagina(request, "operador.html", titulo="Editar Operador" if oid else "Nuevo Operador", valores=v, roles=ROLES,
                   routers=routers, permisos=permisos.vista(v.pop("acceso", "")), erp=erp, roles_erp=ROLES_ERP,
                   tipos_erp=accesos.TIPOS_ERP, perfiles_erp={k: (sorted(roles_permisos._activos(roles_permisos.acceso_de_perfil(k))) or ["p:" + x for x in accesos.PERFILES.get(k, [])])
                                                            for k, _ in accesos.TIPOS_ERP},
                   roles_perm=roles_permisos.roles(), rol_actual=roles_permisos.de_operador(oid),
                   roles_campos={str(x["id"]): roles_permisos.campos_de(x["id"]) for x in roles_permisos.roles()})


@r.post("/ajustes/operadores/{oid:int}")
@r.post("/ajustes/operadores/nuevo")
async def operador_guardar(request: Request, oid: int = 0):
    form = await request.form()
    try:
        g = lambda k: (form.get(k) or "").strip()  # noqa: E731
        datos = {k: g(k) for k in ("nombre", "username", "correo", "movil", "fb", "twitter", "privilege", "estado",
                                   "inicio_acceso", "fin_acceso", "token_api")}
        if not datos["nombre"] or not datos["username"]:
            raise ValueError("Nombre y Usuario son obligatorios")
        nodos = [x for x in form.getlist("nodo") if x]
        datos["nodo"] = "%%" if (not nodos or "%%" in nodos) else ",".join(nodos)
        datos["mail"] = "1" if form.get("mail") else "0"
        datos["api"] = "1" if form.get("api") else "0"
        datos["comision_cobro"] = g("comision_cobro") or "0"
        datos["dia_acceso"] = ",".join("1" if form.get(f"dia{i}") else "0" for i in range(7))
        clave, repite = form.get("clave_nueva") or "", form.get("clave_repite") or ""
        if clave != repite:
            raise ValueError("Las contraseñas no coinciden")
        if valor("SELECT COUNT(*) FROM login WHERE username=:u AND id<>:i", u=datos["username"], i=oid):
            raise ValueError("Ese usuario ya existe")
        actual = valor("SELECT acceso FROM login WHERE id=:i", i=oid) if oid else ""
        rol_perm = int(form.get("rol_perm") or 0) if str(form.get("rol_perm") or "").isdigit() else 0
        if rol_perm and oid == 1:
            raise ValueError("El administrador principal no lleva rol de permisos")
        if rol_perm:  # con rol: los permisos son los del rol (los interruptores van deshabilitados y no llegan)
            datos["acceso"] = permisos.guardar(actual or "", {c: "1" for c in roles_permisos.campos_de(rol_perm)})
        else:
            datos["acceso"] = permisos.guardar(actual or "", form)
        from . import accesos
        perfil = datos["privilege"][4:] if datos["privilege"].startswith("erp:") else ""
        if perfil and perfil not in dict(accesos.TIPOS_ERP):
            raise ValueError("Tipo de operador no válido")
        solo_erp = bool(perfil)
        if solo_erp:  # en la tabla login queda un tipo de MikroWISP (Vendedor o Soporte técnico); el tipo ERP va aparte
            datos["privilege"] = "2" if perfil in ("tecnico", "lider_cuadrilla") else "3"
        dni = "".join(ch for ch in g("dni") if ch.isalnum())
        if dni and valor("SELECT COUNT(*) FROM iw_erp_acceso WHERE dni=:d AND login_id<>:i", d=dni, i=oid):
            raise ValueError(f"El DNI {dni} ya está puesto en otro operador")
        if not oid:
            if not clave:
                raise ValueError("La contraseña es obligatoria para un operador nuevo")
            datos.update(password="", chat="0", timeout="0", avatar="", color_avatar="#348fe2", recover="",
                         new_password="", twofactor="")
        oid = crud.guardar("login", "id", oid, datos)
        accesos.guardar_operador(oid, dni, solo_erp, int(request.state.op["id"]), perfil)
        roles_permisos.asignar(oid, rol_perm)
        from . import acceso as _acceso
        _acceso.olvidar(oid)  # los permisos nuevos rigen de inmediato
        if clave:
            h = bcrypt.hashpw(clave.encode(), bcrypt.gensalt()).decode()
            with engine.begin() as c:
                c.execute(text("REPLACE INTO iw_operador_clave (login_id, hash) VALUES (:i, :h)"), {"i": oid, "h": h})
    except Exception as e:  # noqa: BLE001
        return _ir(f"/ajustes/operadores/{oid or 'nuevo'}", error=str(e))
    return _ir(f"/ajustes/operadores/{oid}", ok="Operador guardado")


@r.post("/ajustes/operadores/{oid:int}/estado")
def operador_estado(request: Request, oid: int):
    """Activa o desactiva un operador. Desactivado no puede entrar, pero sigue en la lista y su historial
    (log, instalaciones, tickets, pagos) conserva su nombre."""
    if oid == request.state.op["id"] or oid == 1:
        return _ir("/ajustes/operadores", error="No puedes desactivar tu propio usuario ni al administrador principal")
    x = fila("SELECT id, username, estado FROM login WHERE id=:i", i=oid)
    if not x:
        return _ir("/ajustes/operadores", error="Operador no encontrado")
    nuevo = 0 if int(x["estado"] or 0) == 1 else 1
    with engine.begin() as c:
        c.execute(text("UPDATE login SET estado=:e WHERE id=:i"), {"e": nuevo, "i": oid})
    from . import acceso
    acceso.olvidar(oid)
    crud.log(0, int(request.state.op["id"]), f"Operador {x['username']} {'activado' if nuevo else 'desactivado'}")
    return _ir("/ajustes/operadores", ok=f"Operador {x['username']} {'activado' if nuevo else 'desactivado (ya no puede entrar; su historial se conserva)'}")


@r.post("/ajustes/operadores/{oid:int}/eliminar")
def operador_eliminar(request: Request, oid: int):
    """Ya no se eliminan operadores: esta ruta antigua solo lo desactiva."""
    if oid == request.state.op["id"] or oid == 1:
        return _ir("/ajustes/operadores", error="No puedes desactivar tu propio usuario ni al administrador principal")
    with engine.begin() as c:
        c.execute(text("UPDATE login SET estado=0 WHERE id=:i"), {"i": oid})
    from . import acceso
    acceso.olvidar(oid)
    crud.log(0, int(request.state.op["id"]), f"Operador #{oid} desactivado")
    return _ir("/ajustes/operadores", ok="Operador desactivado (los operadores ya no se eliminan; su historial se conserva)")


# ---------------------------------------------------------------- tablas simples (CRUD)
TABLAS = {
    "pasarelas": ("Pasarelas de pago (formas de pago)", "pasarelaotros",
                  [("", [Campo("pasarela", "Nombre", requerido=True), Campo("dsp1", "Descripción 1"),
                                      Campo("dsp2", "Descripción 2"), Campo("dsp3", "Descripción 3"),
                                      Campo("dsp4", "Descripción 4")])],
                  [("id", "ID", ""), ("pasarela", "Tipo", "link"), ("dsp1", "Descrip. 1", ""), ("dsp2", "Descrip. 2", ""),
                   ("dsp3", "Descrip. 3", ""), ("dsp4", "Descrip. 4", "")]),
    "tickets": ("Departamentos", "departamentos",
                [("", [Campo("dp", "Nombre Departamento", requerido=True), Campo("dsp", "Descripción", "area", requerido=True),
                     Campo("maildp", "Correo", "correo", requerido=True), Campo("color", "Color Etiqueta", "color", ayuda="Ejm: #00e6ac"),
                     Campo("portal", "Mostrar en portal cliente", "switch")])],
                [("id", "ID", ""), ("dp", "Nombre departamento", "link"), ("dsp", "Descripción", "html"), ("maildp", "Correo", "")]),
    "zonas": ("Lista Ubicaciones", "zonas", [("", [Campo("zona", "Nombre Ubicación", requerido=True)])],
              [("id", "ID", ""), ("zona", "Ubicación", "link"), ("activos", "Activos", "badge"), ("suspendidos", "Suspendidos", "badge3")]),
    "mensajes-factura": ("Mensajes en factura", "notificaciones_factura",
                         [("", [Campo("nombre", "Nombre", requerido=True), Campo("vencimiento", "Activa hasta", "fecha", requerido=True),
                                Campo("filtro", "Aplicado a", "select", []), Campo("mensaje", "Mensaje", "area", requerido=True)])],
                         [("id", "ID", ""), ("nombre", "Nombre", "link"), ("vencimiento", "Activa hasta", "fecha"),
                          ("aplicado", "Aplicado a", ""), ("aplicados", "Usuarios", "badge"), ("mensaje", "Mensaje", "")]),
    "campos": ("Campos", "newcampos", [("", [Campo("tabla", "Aplica a lista", "lectura"),
                                             Campo("campos", "Campos", "area", nota="Un campo por línea. Se agregan como columnas extra en esa lista.")])],
               [("id", "ID", ""), ("tabla", "Aplica a lista", "link"), ("campos_txt", "Campos", "")]),
}
ENCABEZADOS = {"zonas": "Ubicaciones", "mensajes-factura": "Mensajes Facturas", "campos": "Campos personalizados",
               "tickets": "Departamentos", "pasarelas": None}
NOTAS = {"mensajes-factura": "Permite crear Mensajes Personalizados que serán Mostrados en los PDF de las Facturas/recibos. "
                             "Para esto necesita Agregar el Tag en su plantilla de Factura/Recibo llamado <b>{mensaje_personalizado}</b>"}


PESTANAS_PASARELA = {"pestanas": [("online", "/ajustes/pasarelas-online", "Formas de pago"), ("otras", "/ajustes/pasarelas", "Otras formas de pago")]}
NOMBRES_PASARELA = {"mp": "MercadoPago", "paypal": "PayPal", "culqi": "Culqi", "Niubiz": "Niubiz", "NiubizRest": "Niubiz (REST)",
                    "PagueloFacil": "PagueloFacil", "payu": "PayU", "Stripe": "Stripe", "Openpay": "Openpay", "izipay": "Izipay"}


@r.get("/ajustes/pasarelas-online")
def pasarelas_online(request: Request):
    lista = filas("SELECT id, tipo, pais, estado, sandbox, comision, porcentaje, fijo FROM pasarela ORDER BY id")
    for x in lista:
        x["nombre"] = NOMBRES_PASARELA.get(x["tipo"], (x["tipo"] or "").capitalize())
        x["est"] = "ACTIVO" if (x["estado"] or "") == "on" else "INACTIVO"
        x["est_color"] = "#43a047" if x["est"] == "ACTIVO" else "#b6c2c9"
        x["modo"] = "Pruebas" if (x["sandbox"] or "") == "sandbox" else "Producción"
        x["com"] = f"{x['porcentaje']}% + {x['fijo']}" if int(x["comision"] or 0) else "No"
    return _pagina(request, "lista.html", titulo="Pasarelas de pago", pk="id", filas=lista, pestana="online", **PESTANAS_PASARELA,
                   columnas=[("id", "ID", ""), ("nombre", "Pasarela", "link"), ("pais", "País/Moneda", ""), ("modo", "Modo", ""),
                             ("com", "Comisión al cliente", ""), ("est", "Estado", "lbl")],
                   url_editar="/ajustes/pasarelas-online/{id}",
                   nota="Pasarelas de pago en línea para el portal del cliente. Hoy ninguna está activa en MikroWISP.")


def _g_pasarela():
    return [("Pasarela", [Campo("estado", "Activar", "select", [("on", "Activado"), ("", "Desactivado")]),
                          Campo("sandbox", "Modo", "select", [("live", "Producción"), ("sandbox", "Pruebas (sandbox)")]),
                          Campo("cuenta", "Cuenta / Llave pública"), Campo("pin", "Llave privada / Token", "clave"),
                          Campo("correo", "Correo"), Campo("dias", "Días para pagar", "numero"),
                          Campo("comision", "Cobrar comisión al cliente", "select", [("0", "No"), ("1", "Sí")]),
                          Campo("porcentaje", "Comisión %", "numero"), Campo("fijo", "Comisión fija", "numero")])]


@r.get("/ajustes/pasarelas-online/{pid:int}")
def pasarela_form(request: Request, pid: int):
    v = fila("SELECT * FROM pasarela WHERE id=:i", i=pid) or {}
    t = NOMBRES_PASARELA.get(v.get("tipo"), (v.get("tipo") or "").capitalize())
    return _pagina(request, "form.html", titulo=f"Pasarela {t}", grupos=_g_pasarela(), valores=v, volver="/ajustes/pasarelas-online",
                   secretos={"pin": f"pasarela:{pid}:pin"} if v.get("pin") else {})


@r.post("/ajustes/pasarelas-online/{pid:int}")
async def pasarela_guardar(request: Request, pid: int):
    try:
        crud.guardar("pasarela", "id", pid, crud.valores_form(_todos(_g_pasarela()), await request.form()))
    except Exception as e:  # noqa: BLE001
        return _ir(f"/ajustes/pasarelas-online/{pid}", error=str(e))
    return _ir("/ajustes/pasarelas-online", ok="Pasarela guardada")


def _grupos_de(slug, grupos, iid):
    """Departamentos: al editar, MikroWISP agrega «Asuntos predeterminados» (uno por línea)."""
    if slug == "mensajes-factura":
        cs = list(grupos[0][1])
        cs[2] = Campo("filtro", "Aplicado a", "select", mensajes_factura.opciones_filtro())
        return [("", cs)]
    if slug == "tickets" and iid:
        cs = list(grupos[0][1])
        cs.insert(2, Campo("asuntos", "Asuntos predeterminados", "area", nota="Un asunto por línea."))
        return [("", cs)]
    return grupos


# títulos y tamaño de ventana (nuevo, editar) medidos en MikroWISP
VENTANAS = {"mensajes-factura": ("Nuevo mensaje", "Editar mensaje", "md", "md"), "campos": ("Campos", "Editar campos", "md", "md"),
            "pasarelas": ("Nueva forma de pago", "Editar Forma de pago", "md", "md"),
            "tickets": ("Nuevo departamento", "Editar departamento", "md", "lg"),
            "zonas": ("Nueva Ubicación", "Editar Zona", "sm", "sm")}


def _tabla(slug):
    titulo, tabla, grupos, cols = TABLAS[slug]
    t_nuevo, t_editar, tam_n, tam_e = VENTANAS.get(slug, (titulo, titulo, "md", "md"))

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
        if slug == "mensajes-factura":
            nombres = dict(mensajes_factura.opciones_filtro())
            for x in lista:
                x["aplicado"] = nombres.get(x["filtro"] or "todos", x["filtro"])
        if slug == "campos":
            import json as _json
            for x in lista:
                try:
                    v = _json.loads(x["campos"] or "[]") or []
                except ValueError:
                    v = []
                x["campos_txt"] = ", ".join(str(c.get("nombre", c) if isinstance(c, dict) else c) for c in v)
        columnas = cols or [(k, k.replace("_", " ").capitalize(), "") for k in (lista[0].keys() if lista else ["id"])][:8]
        return _pagina(request, "lista.html", titulo=titulo, pk="id", filas=lista, columnas=columnas,
                       url_nuevo=f"/ajustes/{slug}/nuevo" if grupos and slug != "campos" else None,
                       encabezado=ENCABEZADOS.get(slug, titulo), miga=MIGA(ENCABEZADOS.get(slug) or titulo), nota=NOTAS.get(slug, ""),
                       url_editar=f"/ajustes/{slug}/{{id}}" if grupos else None,
                       url_eliminar=f"/ajustes/{slug}/{{id}}/eliminar" if grupos and slug != "campos" else None, modal_tam=tam_n, modal_tam_editar=tam_e,
                       **(PESTANAS_PASARELA | {"pestana": "otras"} if slug == "pasarelas" else {}))

    if not grupos:
        return

    @r.get(f"/ajustes/{slug}/{{iid:int}}")
    @r.get(f"/ajustes/{slug}/nuevo")
    def _form(request: Request, iid: int = 0):
        v = fila(f"SELECT * FROM {tabla} WHERE id=:i", i=iid) if iid else {}
        if slug == "campos" and v:
            import json as _json
            try:
                lst = _json.loads(v["campos"] or "[]") or []
            except ValueError:
                lst = []
            v = dict(v, campos="\n".join(str(c.get("nombre", c) if isinstance(c, dict) else c) for c in lst))
        return _pagina(request, "form.html", titulo=t_editar if iid else t_nuevo, grupos=_grupos_de(slug, grupos, iid), valores=v,
                       volver=f"/ajustes/{slug}")

    @r.post(f"/ajustes/{slug}/{{iid:int}}")
    @r.post(f"/ajustes/{slug}/nuevo")
    async def _guardar(request: Request, iid: int = 0):
        try:
            datos = crud.valores_form(_todos(_grupos_de(slug, grupos, iid)), await request.form())
            if slug == "tickets" and not iid:
                datos.setdefault("asuntos", "")
            if slug == "mensajes-factura":
                datos["filtro"] = datos.get("filtro") or "todos"
                datos["aplicados"] = mensajes_factura.contar(datos["filtro"])
            if slug == "campos":
                import json as _json
                datos.pop("tabla", None)
                datos["campos"] = _json.dumps([x.strip() for x in (datos.get("campos") or "").splitlines() if x.strip()], ensure_ascii=False)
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


# ---------------------------------------------------------------- Mensajería (Servidores SMS), con la disposición de MikroWISP
# Cada proveedor es una tarjeta (cabecera con su nombre; al abrirla, su formulario). Los campos son las mismas columnas de
# smsconfig que usa MikroWISP: url, userapi, contrasenaapi, idequipo, metodo, limite, pausa, pais y state.
# (campo, etiqueta, tipo) · tipo: t = texto, s = secreto (no se muestra; vacío = sin cambios), r = router, u = puerto USB, m = método
SMS_PROV = {
    12: ("WhatsApp", "fa-brands fa-whatsapp", "#25d366", "", [("userapi", "Token", "s"), ("idequipo", "ID instancia", "t")]),
    8: ("waboxapp", "fa-brands fa-whatsapp", "#25d366", "", [("userapi", "Token", "s"), ("idequipo", "Número (UID)", "t")]),
    10: ("SAC DIGITAL", "fa-solid fa-headset", "#1aa3a3", "", [("userapi", "Token", "s"), ("idequipo", "ID canal", "t")]),
    1: ("nexmo · Vonage", "fa-solid fa-comment-sms", "#222", "", [("userapi", "API Key", "t"), ("contrasenaapi", "API Secret", "s"), ("idequipo", "Remitente", "t")]),
    6: ("Háblame", "fa-solid fa-comments", "#2a6fdb", "", [("idequipo", "Cuenta", "t"), ("userapi", "API Key", "s"), ("contrasenaapi", "Token", "s")]),
    11: ("PBX HOSTING (México)", "fa-solid fa-phone-volume", "#2a6fdb", "", [("userapi", "Usuario", "t"), ("contrasenaapi", "Contraseña", "s")]),
    5: ("SMS MASIVOS", "fa-solid fa-envelopes-bulk", "#1f5fc4", "", [("userapi", "Usuario", "t"), ("contrasenaapi", "Contraseña", "s")]),
    2: ("SMS Gateway (Android)", "fa-brands fa-android", "#3ddc84", "", [("userapi", "Token", "s"), ("idequipo", "ID dispositivo", "t"), ("contrasenaapi", "Clave", "s")]),
    4: ("MikroTik", "fa-solid fa-network-wired", "#293239", "Ver lista de modems soportados", [("idequipo", "Router Mikrotik", "r"), ("contrasenaapi", "Puerto USB", "u")]),
    15: ("wiivo", "fa-regular fa-comment-dots", "#2bb673", "Permite enviar mensajes al WhatsApp del cliente. Más detalles https://wiivo.net/",
         [("userapi", "API KEY", "s"), ("idequipo", "Identificador", "t")]),
    14: ("wassenger", "fa-solid fa-message", "#2563eb", "", [("userapi", "API Key", "s"), ("idequipo", "ID dispositivo", "t")]),
    16: ("AutomatizadoVIP", "fa-solid fa-robot", "#f97316", "", [("url", "URL API", "t"), ("userapi", "Token", "s"), ("idequipo", "Instancia", "t")]),
    17: ("CRMINBOX", "fa-solid fa-inbox", "#111827", "Permite enviar mensajes al WhatsApp del cliente. Más detalles https://crminbox.io/",
         [("url", "Sub Dominio", "t"), ("idequipo", "ID Dispositivo", "t"), ("userapi", "Api Key", "s")]),
    9: ("connectus", "fa-solid fa-tower-broadcast", "#0ea5e9", "", [("userapi", "Account SID", "t"), ("contrasenaapi", "Token", "s")]),
    7: ("whatsmsapi", "fa-brands fa-whatsapp", "#25d366", "", [("userapi", "API Key", "s")]),
    3: ("GATEWAY GENÉRICO", "fa-solid fa-code", "#374151", "", [("url", "URL Gateway", "t"), ("userapi", "Parámetros", "t"), ("metodo", "Método", "m"),
                                                              ("contrasenaapi", "Token Authorization Bearer", "s")]),
}
PAISES = [("0", "Ninguno"), ("51", "Peru (+51)"), ("52", "Mexico (+52)"), ("54", "Argentina (+54)"), ("56", "Chile (+56)"), ("57", "Colombia (+57)"),
          ("58", "Venezuela (+58)"), ("591", "Bolivia (+591)"), ("593", "Ecuador (+593)"), ("595", "Paraguay (+595)"), ("598", "Uruguay (+598)"),
          ("502", "Guatemala (+502)"), ("503", "El Salvador (+503)"), ("504", "Honduras (+504)"), ("505", "Nicaragua (+505)"),
          ("506", "Costa Rica (+506)"), ("507", "Panamá (+507)"), ("1", "EE.UU. / Canadá (+1)"), ("34", "España (+34)")]


@r.get("/ajustes/sms")
def sms(request: Request, abrir: int = 0):
    """Servidores SMS (Julio, 20/12): solo Gateway Genérico (lado SMS + lado WhatsApp por Chatwoot) y Telegram.
    Los demás proveedores de MikroWISP siguen en smsconfig pero ya no se muestran; se agregan cuando se contrate uno."""
    from . import notificar as nt
    from . import sms as _sms
    x = fila("SELECT * FROM smsconfig WHERE id=3") or {}
    pend = valor("SELECT COUNT(*) FROM smsmensajes WHERE stado='pendiente' AND creado >= NOW() - INTERVAL 48 HOUR AND proveedor NOT IN (12, 20)")
    pend_wa = valor("SELECT COUNT(*) FROM smsmensajes WHERE stado='pendiente' AND creado >= NOW() - INTERVAL 48 HOUR AND proveedor=12")
    pruebas = filas("SELECT id, enviado, ndestino, stado, proveedor, error FROM smsmensajes WHERE user=0 AND adjunto='prueba' ORDER BY id DESC LIMIT 8")
    w, tg = nt.conf(nt.WA_CLAVES), nt.conf(nt.TG_CLAVES)
    vinculados = valor("SELECT COUNT(*) FROM tblavisouser WHERE id_telegram>0") or 0
    return _pagina(request, "sms.html", x=x, tiene_token=bool((x.get("contrasenaapi") or "").strip()), wa=w, wa_token=bool(w["wa_token"]),
                   tg=tg, tg_token=bool(tg["tgc_token"]), vinculados=vinculados, sms_auto=_sms.auto(), sms_pend=pend, wa_pend=pend_wa,
                   pruebas=pruebas, prueba=request.query_params.get("prueba", ""), tab=request.query_params.get("tab", "sms"))


@r.post("/ajustes/sms/probar")
async def sms_probar(request: Request):
    from . import notificar as nt
    from . import sms as _sms
    f = await request.form()
    num = (f.get("numero") or "").strip()
    canal = "wa" if f.get("canal") == "wa" else "sms"
    texto = (f.get("texto") or "").strip() or f"Prueba de Inventa ISP por {'WhatsApp' if canal == 'wa' else 'SMS'}: el envio funciona."
    ok, det = nt.enviar_wa(num, texto) if canal == "wa" else _sms.enviar(num, texto)
    with engine.begin() as c:
        c.execute(text("INSERT INTO smsmensajes (user, enviado, ndestino, stado, mensaje, proveedor, error, adjunto, creado, w, archivo) "
                       "VALUES (0, NOW(), :n, :s, :m, :p, :e, 'prueba', NOW(), 0, '')"),
                  {"n": num, "s": "enviado" if ok else "error", "m": nt._lat1(texto), "p": nt.WA if canal == "wa" else 3, "e": "" if ok else det[:500]})
    nombre = "WhatsApp" if canal == "wa" else "SMS"
    crud.log(0, int(request.state.op["id"]), f"{nombre} de prueba a {num}: {'enviado' if ok else 'error'}")
    return RedirectResponse(f"/ajustes/sms?tab=prueba&prueba={quote(det)}&" + (f"ok={quote(nombre + ' de prueba enviado a ' + num)}" if ok
                                                                              else f"error={quote('No se pudo enviar el ' + nombre + ' de prueba')}"), status_code=303)


@r.post("/ajustes/sms/wtp")
async def sms_wtp(request: Request):
    """Lado WhatsApp del Gateway Genérico: Chatwoot (el mismo de inventaBOT)."""
    from . import notificar as nt
    f = await request.form()
    url = (f.get("wa_url") or "").strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        return _ir("/ajustes/sms?tab=wtp", error="La URL de Chatwoot debe empezar con https://")
    datos = {"wa_url": url, "wa_cuenta": "".join(ch for ch in (f.get("wa_cuenta") or "1") if ch.isdigit()) or "1",
             "wa_inbox": "".join(ch for ch in (f.get("wa_inbox") or "") if ch.isdigit()),
             "wa_tipo": "oficial" if f.get("wa_tipo") == "oficial" else "no_oficial",
             "wa_pausa": str(max(0, min(10, int("0" + "".join(ch for ch in (f.get("wa_pausa") or "0") if ch.isdigit()))))),
             "wa_costo": (f.get("wa_costo") or "").strip()[:10], "wa_activo": "on" if f.get("wa_activo") else "",
             "wa_tope_dia": str(max(1, int("0" + "".join(ch for ch in (f.get("wa_tope_dia") or "") if ch.isdigit())) or nt.WA_TOPE_DEFECTO))}
    if (f.get("wa_token") or "").strip():
        datos["wa_token"] = f.get("wa_token").strip()
    for k, v in datos.items():
        nt.guardar_ajuste(k, v)
    crud.log(0, int(request.state.op["id"]), "Servidores SMS: Configuración WTP (Chatwoot) guardada" + (" y activada" if datos["wa_activo"] else ""))
    return _ir("/ajustes/sms?tab=wtp", ok="Configuración WTP guardada" + (" (activo)" if datos["wa_activo"] else " (apagado)"))


@r.get("/ajustes/sms/wtp/bandejas")
def sms_wtp_bandejas(request: Request):
    from fastapi.responses import JSONResponse
    from . import notificar as nt
    ok, res = nt.wa_bandejas()
    return JSONResponse({"ok": ok, "bandejas": res if ok else [], "error": "" if ok else res})


@r.post("/ajustes/sms/telegram")
async def sms_telegram(request: Request):
    """Bot de Telegram que envía los avisos a los clientes (puede ser el mismo de Ajustes › Cloud o uno aparte)."""
    from . import notificar as nt
    f = await request.form()
    datos = {"tgc_nombre": (f.get("tgc_nombre") or "").strip()[:60],
             "tgc_pausa": str(max(0, min(10, int("0" + "".join(ch for ch in (f.get("tgc_pausa") or "0") if ch.isdigit()))))),
             "tgc_activo": "on" if f.get("tgc_activo") else ""}
    if (f.get("tgc_token") or "").strip():
        datos["tgc_token"] = f.get("tgc_token").strip()
    for k, v in datos.items():
        nt.guardar_ajuste(k, v)
    crud.log(0, int(request.state.op["id"]), "Servidores SMS: Telegram (clientes) guardado" + (" y activado" if datos["tgc_activo"] else ""))
    return _ir("/ajustes/sms?tab=sms", ok="Telegram guardado" + (" (activo)" if datos["tgc_activo"] else " (apagado)"))


@r.post("/ajustes/sms/telegram/probar")
async def sms_telegram_probar(request: Request):
    from . import notificar as nt
    f = await request.form()
    chat = (f.get("chat") or "").strip()
    ok, det = nt.enviar_tg(chat, (f.get("texto") or "").strip() or "Prueba de Inventa ISP por Telegram: el envio funciona.")
    return _ir("/ajustes/sms?tab=sms", **({"ok": f"Telegram de prueba enviado a {chat}"} if ok else {"error": f"Telegram: {det}"}))


@r.post("/ajustes/sms/cola")
async def sms_cola(request: Request):
    f = await request.form()
    v = "on" if f.get("auto") else ""
    with engine.begin() as c:
        c.execute(text("INSERT INTO iw_ajustes (clave, valor) VALUES ('sms_envio_auto', :v) ON DUPLICATE KEY UPDATE valor=:v"), {"v": v})
    crud.log(0, int(request.state.op["id"]), f"Envío automático de la cola de SMS {'ACTIVADO' if v else 'desactivado'}")
    return _ir("/ajustes/sms?tab=prueba", ok="Envío automático " + ("activado" if v else "desactivado"))


@r.get("/ajustes/sms/{iid:int}")
def sms_form(request: Request, iid: int):
    return _ir(f"/ajustes/sms?abrir={iid}")


@r.post("/ajustes/sms/{iid:int}")
async def sms_guardar(request: Request, iid: int):
    prov = SMS_PROV.get(iid) if iid == 3 else None  # solo queda el Gateway Genérico (Julio, 20/12)
    if not prov or not fila("SELECT id FROM smsconfig WHERE id=:i", i=iid):
        return _ir("/ajustes/sms", error="Proveedor no encontrado")
    f = await request.form()
    datos = {}
    for campo, _, tipo in prov[4]:
        v = (f.get(campo) or "").strip()
        if tipo == "s" and not v:
            continue  # secreto vacío = sin cambios
        datos[campo] = v
    for campo in ("limite", "pausa", "pais"):
        try:
            datos[campo] = max(0, int(f.get(campo) or 0))
        except ValueError:
            return _ir("/ajustes/sms?tab=sms", error="Límite y pausa deben ser números")
    datos["state"] = "on" if f.get("state") else ""
    if datos["state"] == "on":
        with engine.begin() as c:
            c.execute(text("UPDATE smsconfig SET state='' WHERE id<>:i"), {"i": iid})
    crud.guardar("smsconfig", "id", iid, datos)
    crud.log(0, int(request.state.op["id"]), f"Servidores SMS: {prov[0]} guardado" + (" y activado" if datos["state"] else ""))
    return _ir("/ajustes/sms?tab=sms", ok=f"{prov[0]}: cambios guardados" + (" (es el gateway activo)" if datos["state"] else ""))


# ---------------------------------------------------------------- Plantillas de configuración y cambios masivos
def _opc_config():
    """Mismos campos y valores que la configuración de facturación del cliente (MikroWISP)."""
    from .clientes import AVISOS, DIAS_ANTES, GRACIA, IMPUESTO, MESES_CORTE, RECORDATORIO
    return [
        Campo("tipopago", "Tipo", "select", [("0", "Prepago (Adelantado)"), ("1", "Postpago (Vencido)")]),
        Campo("diapago", "Día pago", "select", [(str(i), f"{i:02d}") for i in range(1, 29)]),
        Campo("diafactura", "Crear Factura", "select", DIAS_ANTES),
        Campo("impuesto", "Tipo impuesto", "select", IMPUESTO),
        Campo("corteautomatico", "Días de gracia", "select", GRACIA),
        Campo("meses", "Aplicar Corte", "select", MESES_CORTE),
        Campo("limit_velocidad", "Bajar Velocidad", "select", [("0", "Desactivado"), ("1", "Activar")]),
        Campo("mora", "Aplicar Mora", "select", [("", "NO aplicar mora"), ("on", "SI aplicar mora")]),
        Campo("reconexion", "Cobrar Reconexión", "select", [("", "NO cobrar reconexión"), ("on", "SI cobrar reconexión")]),
        Campo("imp1", "Impuesto #1 (%)", "numero"), Campo("imp2", "Impuesto #2 (%)", "numero"), Campo("imp3", "Impuesto #3 (%)", "numero"),
        Campo("tipoaviso", "Aviso nueva factura", "select", AVISOS),
        Campo("avisopantalla", "Aviso en Pantalla", "select", DIAS_ANTES),
        Campo("tiporecordatorio", "Recordatorios de pago", "select", AVISOS),
        Campo("avisosms", "Recordatorio #1", "select", RECORDATORIO),
        Campo("avisosms2", "Recordatorio #2", "select", RECORDATORIO),
        Campo("avisosms3", "Recordatorio #3", "select", RECORDATORIO),
    ]




def _campos_plantilla():
    opc = {c.nombre: c for c in _opc_config()}
    imp = [Campo(f"imp{i}", f"Impuesto #{i} (%)", "numero", ayuda="* Dejar en 0 (cero) para quedar deshabilitado") for i in (1, 2, 3)]
    return [("Plantilla", [Campo("nombre", "Nombre Plantilla", requerido=True)]),
            ("Facturación", [opc[k] for k in ("tipopago", "diapago", "diafactura", "impuesto", "corteautomatico", "meses", "mora", "reconexion")]
             + [Campo("monto_mora", "Monto Mora", "numero"), Campo("monto_reconexion", "Monto Reconexión", "numero")]),
            ("Otros Impuestos", imp),
            ("Notificaciones", [opc[k] for k in ("tipoaviso", "avisopantalla", "tiporecordatorio", "avisosms", "avisosms2", "avisosms3")])]


@r.get("/ajustes/plantillas")
def plantillas(request: Request, pid: int = 0):
    from . import phpser
    lista = filas("SELECT id, nombre, data FROM predeterminado ORDER BY id")
    sel = next((x for x in lista if int(x["id"]) == pid), None)  # como MikroWISP: al entrar no hay plantilla elegida
    v = {"tipopago": "0", "diapago": "1", "diafactura": "0", "impuesto": "NO", "corteautomatico": "0", "meses": "0",
         "tipoaviso": "0", "avisopantalla": "0", "tiporecordatorio": "0", "avisosms": "0", "avisosms2": "0", "avisosms3": "0", "nombre": ""}
    if sel:
        d = phpser.loads(sel["data"] or "")
        v = {**(d.get("config") or {}), "nombre": sel["nombre"]}
        for i, x in (d.get("impuestos") or {}).items():
            v[f"imp{i}"] = x
    selector = ('<form class="herr"><label>Seleccionar Plantilla <select class="f" name="pid" onchange="this.form.submit()">' +
                "".join(f'<option value="{x["id"]}" {"selected" if sel and x["id"] == sel["id"] else ""}>{x["nombre"]}</option>' for x in lista) +
                '</select></label></form>')
    v.setdefault("monto_mora", "0")
    v.setdefault("monto_reconexion", "0")
    opc = {c.nombre: c for c in _opc_config()}
    return _pagina(request, "plantilla_config.html", lista=lista, sel=sel, v=v, opc=opc)


@r.post("/ajustes/plantillas")
async def plantillas_guardar(request: Request, pid: int = 0):
    from . import phpser
    form = await request.form()
    campos = [c for _, cs in _campos_plantilla() for c in cs]
    d = crud.valores_form(campos, form)
    nombre = d.pop("nombre")
    imp = {i: d.pop(f"imp{i}", "0") or "0" for i in (1, 2, 3)}
    cfg = {"tipopago": "1", "diapago": "1", "diafactura": "8", "impuesto": "NO", "corteautomatico": "3", "meses": "1",
           "mora": "", "reconexion": "", "afip": "", "afip_punto_venta": "", "afip_condicion_iva": "Consumidor Final",
           "afip_condicion_venta": "Contado", "afip_automatico": "0", "tipoaviso": "0", "avisopantalla": "0",
           "tiporecordatorio": "0", "avisosms": "0", "avisosms2": "0", "avisosms3": "0", "monto_mora": "0", "monto_reconexion": "0"}
    cfg.update({k: str(v_) for k, v_ in d.items()})
    if form.get("nueva"):  # «Guardar Nueva plantilla»
        pid = 0
    data = phpser.dumps({"config": cfg, "impuestos": imp})
    actual = fila("SELECT id, nombre FROM predeterminado WHERE id=:i", i=pid)
    with engine.begin() as c:
        if actual:  # «Guardar cambios»: actualiza la plantilla elegida (también su nombre)
            c.execute(text("UPDATE predeterminado SET nombre=:n, data=:d WHERE id=:i"), {"n": nombre, "d": data, "i": pid})
        else:
            pid = c.execute(text("INSERT INTO predeterminado (nombre, data) VALUES (:n, :d)"), {"n": nombre, "d": data}).lastrowid
    from . import cargos
    cargos.limpiar_cache()
    return _ir(f"/ajustes/plantillas?pid={pid}", ok="Plantilla guardada")


@r.get("/ajustes/plantillas/{pid:int}.json")
def plantilla_json(pid: int):
    from fastapi.responses import JSONResponse
    from . import phpser
    x = fila("SELECT data FROM predeterminado WHERE id=:i", i=pid)
    return JSONResponse((phpser.loads(x["data"]).get("config") or {}) if x else {})


@r.get("/ajustes/masivos")
def masivos(request: Request):
    """Cambios masivos con la misma disposición que MikroWISP: filtros arriba, paneles Facturación y Notificaciones."""
    pops = [("", "Cualquiera")] + [(str(x["id"]), x["nodo"]) for x in filas("SELECT id, nodo FROM server ORDER BY id")]
    planes = [("", "Cualquiera")] + [(str(x["id"]), x["plan"]) for x in filas("SELECT id, plan FROM perfiles ORDER BY id")]
    zonas = [("", "Cualquiera")] + [(str(x["id"]), x["zona"]) for x in filas("SELECT id, zona FROM zonas ORDER BY id")]
    filtros = [Campo("f_nodo", "Filtrar por Router", "select", pops), Campo("f_perfil", "Filtrar por Plan", "select", planes),
               Campo("f_estado", "Estado del cliente", "select", [("", "Cualquiera"), ("ACTIVO", "ACTIVO"), ("SUSPENDIDO", "SUSPENDIDO"), ("RETIRADO", "RETIRADO")]),
               Campo("f_zona", "Filtrar por Ubicación", "select", zonas),
               Campo("f_diapago", "Filtrar por Día de pago", "select", [("", "Cualquiera")] + [(str(i), f"{i:02d}") for i in range(1, 29)])]
    cs = _opc_config()
    noti_k = ("tipoaviso", "avisopantalla", "tiporecordatorio", "avisosms", "avisosms2", "avisosms3")
    notas = {"corteautomatico": "*días tolerancia para aplicar corte",
             "limit_velocidad": "*Baja la velocidad del cliente cuando vence una Factura, este se aplica solo si ha configurado «Aplicar Corte» + de un mes de vencido.",
             "imp1": "* Dejar en 0 (cero) para quedar deshabilitado", "imp2": "* Dejar en 0 (cero) para quedar deshabilitado",
             "imp3": "* Dejar en 0 (cero) para quedar deshabilitado", "avisopantalla": "* Aviso solo en páginas HTTP",
             "avisosms3": "* Días antes/después del vencimiento de una factura"}
    total = valor("SELECT COUNT(*) FROM tblavisouser a JOIN usuarios u ON u.id=a.cliente") or 0
    return _pagina(request, "masivos.html", filtros=filtros, fact=[c for c in cs if c.nombre not in noti_k],
                   noti=[c for c in cs if c.nombre in noti_k], notas=notas, total=total)


@r.get("/ajustes/masivos/contar")
def masivos_contar(request: Request):
    where, p = _filtro_masivo(dict(request.query_params))
    return JSONResponse({"n": int(valor(f"SELECT COUNT(*) FROM tblavisouser a JOIN usuarios u ON u.id=a.cliente WHERE {where}", **p) or 0)})


def _filtro_masivo(form):
    cond, p = ["1=1"], {}
    if form.get("f_estado"):
        cond.append("u.estado=:e"); p["e"] = form["f_estado"]
    if form.get("f_zona"):
        cond.append("a.zona=:z"); p["z"] = form["f_zona"]
    if form.get("f_diapago"):
        cond.append("a.diapago=:dp"); p["dp"] = form["f_diapago"]
    if form.get("f_nodo"):
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.nodo=:n)"); p["n"] = form["f_nodo"]
    if form.get("f_perfil"):
        cond.append("EXISTS (SELECT 1 FROM tblservicios s WHERE s.idcliente=u.id AND s.idperfil=:pf)"); p["pf"] = form["f_perfil"]
    return " AND ".join(cond), p


@r.post("/ajustes/masivos")
async def masivos_aplicar(request: Request):
    form = dict(await request.form())
    cambios = {c.nombre: form[c.nombre] for c in _opc_config() if c.tipo == "select" and form.get(c.nombre, "__") != "__"}
    imps = {k: (form.get(k) or "").strip() for k in ("imp1", "imp2", "imp3")}
    if any(imps.values()):
        from . import phpser
        cambios["otros_impuestos"] = phpser.dumps({1: imps["imp1"] or "0", 2: imps["imp2"] or "0", 3: imps["imp3"] or "0"})
    if not cambios:
        return _ir("/ajustes/masivos", error="No elegiste ningún cambio")
    where, p = _filtro_masivo(form)
    n = valor(f"SELECT COUNT(*) FROM tblavisouser a JOIN usuarios u ON u.id=a.cliente WHERE {where}", **p)
    if form.get("confirmar") != "1":
        ocultos = "".join(f'<input type="hidden" name="{k}" value="{v}">' for k, v in form.items())
        oc = {c.nombre: c for c in _opc_config()}
        resumen = ", ".join(f"{oc[k].etiqueta if k in oc else k} → {dict(oc[k].opciones).get(v, v) if k in oc else 'Otros impuestos'}" for k, v in cambios.items())
        html = (f'<form method="post">{ocultos}<input type="hidden" name="confirmar" value="1">'
                f'<p>Se cambiará <b>{resumen}</b> en <b>{n}</b> clientes.</p>'
                f'<button class="btn prim">Aplicar cambios</button> <a class="btn" href="/ajustes/masivos">Cancelar</a></form>')
        return _pagina(request, "lista.html", titulo="Confirmar cambios masivos", pk="x", filas=[], columnas=[], pie=html)
    sets = ", ".join(f"a.`{k}`=:c_{k}" for k in cambios)
    from . import trazas
    antes = trazas.configs(where, **p)
    with engine.begin() as c:
        c.execute(text(f"UPDATE tblavisouser a JOIN usuarios u ON u.id=a.cliente SET {sets} WHERE {where}"),
                  {**p, **{f"c_{k}": v for k, v in cambios.items()}})
    despues = trazas.configs(where, **p)
    trazas.registrar_varios([(cid, antes[cid], despues.get(cid, {})) for cid in antes], int(request.state.op["id"]),
                            "Cambios realizados mediante configuración masiva")
    from . import crud
    oc = {c.nombre: c for c in _opc_config()}
    crud.log(0, int(request.state.op["id"]), f"Cambios masivos a {n} clientes: " + ", ".join(
        f"{oc[k].etiqueta if k in oc else k} -> {dict(oc[k].opciones).get(v, v) if k in oc else 'Otros impuestos'}" for k, v in cambios.items()))
    return _ir("/ajustes/masivos", ok=f"Cambios aplicados a {n} clientes")


# ---------------------------------------------------------------- Base de datos, logs, sistema, servidor, freeradius
@r.get("/ajustes/base-datos")
def base_datos(request: Request):
    lista = filas("SELECT table_name tabla, table_rows filas_n, ROUND((data_length+index_length)/1048576,1) mb "
                  "FROM information_schema.tables WHERE table_schema=DATABASE() ORDER BY (data_length+index_length) DESC")
    total = sum(float(x["mb"] or 0) for x in lista)
    barra = '<a class="btn" href="/ajustes/base-datos/descargar"><i class="fa-solid fa-download"></i> Descargar base de datos</a>'
    return _pagina(request, "lista.html", titulo=f"Tablas Base de datos · Tamaño {total:.1f} MB", pk="tabla", filas=lista, barra=barra,
                   encabezado="Base de datos", miga=MIGA("Base de datos"),
                   columnas=[("tabla", "Nombre de la tabla", ""), ("filas_n", "Filas", "num"), ("mb", "Tamaño MB", "num")])


@r.get("/ajustes/base-datos/descargar")
def base_datos_descargar():
    """Descarga el respaldo completo más reciente (el de las 11:55 o uno hecho a mano)."""
    import os
    arch = [n for n in os.listdir("/backups") if n.startswith("Backup_inventawisp_")] if os.path.isdir("/backups") else []
    if not arch:
        return _ir("/ajustes/base-datos", error="Aún no hay respaldos")
    return descargar_backup(max(arch, key=lambda n: os.stat(f"/backups/{n}").st_mtime))


@r.get("/ajustes/logs")
def logs(request: Request, desde: str = "", hasta: str = "", tab: str = "sistema"):
    """Log sistema y Log acceso, como MikroWISP: rango de fechas en la barra (por defecto el mes actual)."""
    from .finanzas import _barra_rango, _rango_mes
    d, h = _rango_mes(desde, hasta)
    pest = [("sistema", f"/ajustes/logs?desde={d}&hasta={h}", "Log sistema"), ("acceso", f"/ajustes/logs?tab=acceso&desde={d}&hasta={h}", "Log acceso"),
            ("errores", f"/ajustes/logs?tab=errores&desde={d}&hasta={h}", "Errores")]
    barra = _barra_rango(d, h)
    barra = barra.replace('</form>', f'<input type="hidden" name="tab" value="{tab if tab in ("acceso", "errores") else "sistema"}"></form>')
    if tab == "errores":  # errores inesperados que Inventa ISP registra solo (main.error_inesperado)
        try:
            lista = filas("SELECT e.id, DATE_FORMAT(e.fecha,'%d/%m/%Y %h:%i:%s %p') fecha, e.metodo, e.ruta, e.error, COALESCE(g.username,'') operador "
                          "FROM iw_errores e LEFT JOIN login g ON g.id=e.operador WHERE e.fecha >= :d AND e.fecha < DATE_ADD(:h, INTERVAL 1 DAY) "
                          "ORDER BY e.id DESC LIMIT 2000", d=d, h=h)
        except Exception:  # noqa: BLE001  (aún no hay tabla: ningún error registrado)
            lista = []
        return _pagina(request, "lista.html", titulo="Log", encabezado="Log", miga=MIGA("Log"), pk="id", filas=lista, pestanas=pest, pestana="errores",
                       barra=barra, columnas=[("id", "Código", ""), ("fecha", "Fecha", ""), ("metodo", "Método", ""), ("ruta", "Pantalla", ""),
                                              ("error", "Error", ""), ("operador", "Operador", "")])
    if tab == "acceso":
        lista = filas("SELECT l.id, DATE_FORMAT(l.fecha,'%d/%m/%Y %H:%i:%s') fecha, l.ipadmin ip, COALESCE(g.username, l.idadmin) usuario, l.error detalle "
                      "FROM loglogin l LEFT JOIN login g ON l.idadmin REGEXP '^[0-9]+$' AND g.id=l.idadmin "
                      "WHERE l.fecha >= :d AND l.fecha < DATE_ADD(:h, INTERVAL 1 DAY) ORDER BY l.id DESC LIMIT 5000", d=d, h=h)
        for x in lista:
            x["detalle_color"] = "#00acac" if "xito" in (x["detalle"] or "") else "#ff5b57"
        cols = [("fecha", "Fecha", ""), ("ip", "IP", ""), ("usuario", "Usuario", ""), ("detalle", "Detalle", "lbl")]
        return _pagina(request, "lista.html", titulo="Log", encabezado="Log", miga=MIGA("Log"), pk="id", filas=lista, columnas=cols,
                       pestanas=pest, pestana="acceso", barra=barra)
    lista = filas("SELECT l.id, DATE_FORMAT(l.fechalog,'%d/%m/%Y %h:%i:%s %p') fechalog, u.nombre cliente, l.log, l.data_cambios cambios, "
                  "COALESCE(g.username, '[SISTEMA]') operador FROM logsistema l "
                  "LEFT JOIN usuarios u ON u.id=l.idcliente LEFT JOIN login g ON g.id=l.operador "
                  "WHERE l.fechalog >= :d AND l.fechalog < DATE_ADD(:h, INTERVAL 1 DAY) ORDER BY l.id DESC LIMIT 5000", d=d, h=h)
    for x in lista:
        x["cambios_h"] = (f'<a href="/logs/{x["id"]}/cambios" data-modal="lg"><b>ver cambios</b></a>'
                          if (x["cambios"] or "").startswith('{"anterior"') else "")
    return _pagina(request, "lista.html", titulo="Log", encabezado="Log", miga=MIGA("Log"), pk="id", filas=lista, pestanas=pest,
                   pestana="sistema", barra=barra,
                   columnas=[("fechalog", "Fecha", ""), ("cliente", "Cliente", ""), ("log", "Detalle", "html"),
                             ("cambios_h", "Cambios", "html"), ("operador", "Operador", "")])


def MIGA(x):  # noqa: N802
    return f'<a href="/">Inicio</a> / <a href="/ajustes">Ajustes</a> / <span style="color:#2f6fd6">{x}</span>'


@r.get("/ajustes/sistema")
def sistema(request: Request, tab: str = "backup"):
    import os
    pest = [("backup", "/ajustes/sistema", "Backup Sistema"), ("mant", "/ajustes/sistema?tab=mant", "Mantenimiento")]
    if tab == "mant":
        lista = [{"id": 1, "que": "Log de conexión de clientes (online/offline)", "n": valor("SELECT COUNT(*) FROM radacct")},
                 {"id": 2, "que": "Correos guardados", "n": valor("SELECT COUNT(*) FROM mail")},
                 {"id": 3, "que": "Log del sistema", "n": valor("SELECT COUNT(*) FROM logsistema")},
                 {"id": 4, "que": "SMS enviados", "n": valor("SELECT COUNT(*) FROM smsmensajes")}]
        return _pagina(request, "lista.html", titulo="Sistema · Mantenimiento", encabezado="Sistema", miga=MIGA("sistema"), pk="id", filas=lista, pestanas=pest, pestana="mant",
                       columnas=[("que", "Registros", ""), ("n", "Total", "num")],
                       nota="La purga de registros antiguos se habilitará en producción, después de una copia de seguridad.")
    lista = []
    if os.path.isdir("/backups"):
        from datetime import datetime as _dt
        arch = [n for n in os.listdir("/backups") if n.endswith((".sql.gz", ".zip", ".sql"))]
        for n in sorted(arch, key=lambda n: os.stat(f"/backups/{n}").st_mtime, reverse=True):
            st = os.stat(f"/backups/{n}")
            lista.append({"archivo": n, "fecha": _dt.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M:%S"),
                          "tam": f"{st.st_size / 1048576:.1f} MB",
                          "dl": f'<a href="/ajustes/sistema/backup/{n}" title="Descargar"><i class="fa-solid fa-download"></i></a>'})
    barra = ('<form method="post" action="/ajustes/sistema/subir" enctype="multipart/form-data" style="margin:0">'
             '<label class="btn" title="Sube una copia (.sql.gz, .sql o .zip) para guardarla junto a los respaldos">'
             '<i class="fa-solid fa-plus"></i> Subir Backup <small style="color:#ff5b57">(Max. 20M)</small>'
             '<input type="file" name="archivo" accept=".gz,.sql,.zip" hidden onchange="this.form.submit()"></label></form>')
    return _pagina(request, "lista.html", titulo="Sistema · Backup Sistema", encabezado="Sistema", miga=MIGA("sistema"), pk="archivo",
                   filas=lista, pestanas=pest, pestana="backup", barra=barra,
                   columnas=[("archivo", "Archivo", ""), ("fecha", "Fecha", ""), ("tam", "Tamaño", ""), ("dl", "", "html")],
                   nota="Copia diaria automática de la base de datos a las 11:55 (se conservan 14 días).")


@r.post("/ajustes/sistema/subir")
async def subir_backup(request: Request):
    import os
    import re as _re
    f = (await request.form()).get("archivo")
    nombre = _re.sub(r"[^A-Za-z0-9._-]", "_", getattr(f, "filename", "") or "")
    if not nombre or not nombre.endswith((".sql.gz", ".sql", ".zip")):
        return _ir("/ajustes/sistema", error="Sube un archivo .sql.gz, .sql o .zip")
    datos = await f.read()
    if len(datos) > 20 * 1048576:
        return _ir("/ajustes/sistema", error="El archivo supera 20 MB")
    os.makedirs("/backups", exist_ok=True)
    with open(f"/backups/subido_{nombre}", "wb") as fh:
        fh.write(datos)
    return _ir("/ajustes/sistema", ok=f"Backup subido: subido_{nombre}")


@r.get("/ajustes/sistema/backup/{nombre}")
def descargar_backup(nombre: str):
    import os
    from fastapi.responses import FileResponse
    if "/" in nombre or not nombre.endswith((".sql.gz", ".sql", ".zip")) or not os.path.isfile(f"/backups/{nombre}"):
        return _ir("/ajustes/sistema", error="Archivo no encontrado")
    return FileResponse(f"/backups/{nombre}", filename=nombre)


# ---------------------------------------------------------------- Servidores Cloud (tabla cloud de MikroWISP)
_G = "https://console.cloud.google.com"
NUBES = {
    "telegram": ("Telegram (respaldos y alertas)", "",
                 [("token", "Token del bot", "clave", "*Créalo con @BotFather y agrégalo al grupo de respaldos."),
                  ("idcarpeta", "ID del grupo (chat_id)", "", "*Ej. -1001234567890. Si no lo sabes, deja el bot en el grupo y usa «Detectar grupo»."),
                  ("clienteid", "Hora del respaldo diario", "", "*Formato 24 h, después de la copia de la base de las 11:55. Ej. 12:15")],
                 [("upbackup", "Enviar base de datos"), ("uplog", "Respaldar cada MikroTik (.rsc con contraseñas y .backup sin clave)"),
                  ("upvisitadas", "Alertas de router caído / conectado"), ("estado", "Activar Telegram")]),
    "google_drive": ("Google Drive", "/static/images/drive.svg",
                     [("idcarpeta", "Carpeta Drive ID", "", "*Determina a que carpeta enviará los respaldos."), ("token", "JSON KEY", "area", "")],
                     [("upbackup", "Backup Base de datos"), ("upvisitadas", "Backup IP visitadas"), ("estado", "Activar cloud")]),
    "DriveOAuth": ("Google Drive OAuth 2.0", "/static/images/drive.svg",
                   [("idcarpeta", "Carpeta Drive ID", "", "*Determina a que carpeta enviará los respaldos."), ("clienteid", "ID Cliente", "", ""),
                    ("clientesecret", "Secret Cliente", "clave", ""), ("tokenupdate", "Refresh token", "clave", "")],
                   [("upbackup", "Backup Base de datos"), ("upvisitadas", "Backup IP visitadas"), ("estado", "Activar cloud")]),
}


@r.get("/ajustes/cloud")
def cloud(request: Request):
    from . import respaldo
    respaldo.preparar()
    respaldo.tabla_grupos()
    tg = fila("SELECT * FROM cloud WHERE tipo='telegram' LIMIT 1")
    tg_bot = _tg_bot((tg["token"] or "").strip())
    nubes = []
    for x in filas("SELECT * FROM cloud ORDER BY id"):
        if x["tipo"] not in NUBES or x["tipo"] == "telegram":
            continue
        t, ic, campos, sws = NUBES[x["tipo"]]
        nubes.append({"id": x["id"], "titulo": t, "icono": ic, "campos": campos, "switches": sws, "v": x, "url": _G,
                      "abierto": bool(campos)})
    nubes.sort(key=lambda n: n["v"]["tipo"] != "telegram")
    ult = json.loads(valor("SELECT valor FROM iw_ajustes WHERE clave='respaldo_ultimo'") or "{}")
    gr = respaldo.grupos()
    for g in gr:
        g["bot"] = respaldo.estado_bot(tg["token"].strip(), g["chat_id"]) if tg_bot.get("usuario") and g["activo"] else ""
    # Telegram activado para enviar respaldos, pero no hay ningún grupo que los reciba (o al bot lo sacaron de todos)
    sin_respaldos = tg["estado"] == "on" and "on" in (tg["upbackup"], tg["uplog"]) and not any(
        g["activo"] and g["respaldos"] and g["bot"] != "fuera" for g in gr)
    return _pagina(request, "cloud.html", nubes=nubes, ultimo=ult, tg=tg, tg_bot=tg_bot, tg_grupos=gr, tg_dias=respaldo.DIAS_TG, sin_respaldos=sin_respaldos)


@r.post("/ajustes/cloud/respaldar")
def cloud_respaldar(request: Request):
    from . import respaldo
    threading.Thread(target=respaldo.ejecutar, args=(f"manual ({request.state.op['usuario']})",), daemon=True).start()
    return _ir("/ajustes/cloud", ok="Respaldo iniciado: tarda unos minutos. El resultado aparece abajo y en el grupo de Telegram.")


_TG_BOT: dict[str, tuple[float, dict]] = {}


def _tg_bot(token: str) -> dict:
    """Nombre del bot (@usuario). Se pregunta a Telegram una vez por hora: antes cada carga de la página esperaba la respuesta."""
    import hashlib
    import time as _t
    from . import respaldo
    if not token:
        return {}
    k = hashlib.sha256(token.encode()).hexdigest()
    c = _TG_BOT.get(k)
    if c and _t.time() - c[0] < 3600:
        return c[1]
    r_ = respaldo._tg(token, "getMe", b"", "application/x-www-form-urlencoded", 6)
    v = {"usuario": (r_.get("result") or {}).get("username", ""), "error": "" if r_.get("ok") else (r_.get("description") or "Token no válido")}
    if not v["error"]:
        _TG_BOT[k] = (_t.time(), v)
    return v


@r.post("/ajustes/cloud/telegram")
async def tg_guardar(request: Request):
    from . import respaldo
    respaldo.preparar()
    f = await request.form()
    datos = {"estado": "on" if f.get("estado") else "", "upbackup": "on" if f.get("upbackup") else "",
             "uplog": "on" if f.get("uplog") else "", "upvisitadas": "on" if f.get("upvisitadas") else ""}
    hora = (f.get("hora") or "12:15").strip()
    if len(hora) != 5 or hora[2] != ":" or not (hora[:2] + hora[3:]).isdigit() or int(hora[:2]) > 23 or int(hora[3:]) > 59:
        return _ir("/ajustes/cloud", error="La hora debe tener el formato HH:MM, por ejemplo 12:15")
    datos["clienteid"] = hora
    tok = (f.get("token") or "").strip()
    if tok:
        b = _tg_bot(tok)
        if b.get("error"):
            return _ir("/ajustes/cloud", error=f"Telegram rechazó el token: {b['error']}")
        datos["token"] = tok
    if f.get("desconectar"):
        datos["token"], datos["estado"] = "", ""
    sets = ", ".join(f"{k}=:{k}" for k in datos)
    with engine.begin() as c:
        c.execute(text(f"UPDATE cloud SET {sets} WHERE tipo='telegram'"), datos)
    crud.log(0, int(request.state.op["id"]), "Telegram (respaldos y alertas): " + ("bot desconectado" if f.get("desconectar") else "configuración guardada"))
    return _ir("/ajustes/cloud", ok="Bot desconectado" if f.get("desconectar") else "Configuración de Telegram guardada")


@r.post("/ajustes/cloud/detectar")
def cloud_detectar(request: Request):
    """Lee los últimos mensajes que recibió el bot y agrega los grupos que no estén (escribir algo en el grupo antes)."""
    from . import respaldo
    c = respaldo.conf()
    if not c["token"]:
        return _ir("/ajustes/cloud", error="Primero guarda el token del bot")
    vistos, err = respaldo.detectar_grupos(c["token"])
    if err and not vistos:
        return _ir("/ajustes/cloud", error=f"No se pudo leer Telegram: {err}")
    if not vistos:
        return _ir("/ajustes/cloud", error="El bot no ve ningún grupo: agrégalo al grupo, escribe un mensaje ahí (por ejemplo /start) "
                                           "y vuelve a pulsar Detectar grupo. Si el bot lo usa otro sistema, agrega el grupo por Chat ID.")
    respaldo.tabla_grupos()
    nuevos = []
    with engine.begin() as cx:
        for gid, tit in vistos.items():  # entran sin nada marcado: los respaldos llevan contraseñas y datos de clientes
            if cx.execute(text("INSERT IGNORE INTO iw_tg_grupos (nombre, chat_id, respaldos, alertas) VALUES (:n, :g, 0, 0)"),
                          {"n": tit[:80], "g": gid}).rowcount:
                nuevos.append(tit or gid)
                _log_grupo(request, f"agregado (detectado) «{tit}» ({gid}): sin respaldos ni alertas")
    return _ir("/ajustes/cloud", ok=(f"Agregado: {', '.join(nuevos)}. No recibe nada todavía: pulsa Editar y marca si va a recibir respaldos o alertas.")
               if nuevos else "Los grupos que ve el bot ya estaban en la lista")


def _log_grupo(request: Request, que: str):
    crud.log(0, int(request.state.op["id"]), f"Telegram, grupo {que}")


def _no_respaldos(f, chat: str) -> str:
    """Los respaldos no van a un grupo de avisos de ventas, técnicos o planta: llevan contraseñas y datos de clientes."""
    from .ventas_campo import grupo_de_avisos
    uso = grupo_de_avisos(str(chat)) if f.get("respaldos") else ""
    return f"Ese grupo ya recibe los avisos de {uso}: usa otro grupo para los respaldos, porque llevan contraseñas y datos de clientes" if uso else ""


def _recibe(g) -> str:
    return (f"respaldos {'sí' if int(g['respaldos']) else 'no'}, alertas {'sí' if int(g['alertas']) else 'no'}, "
            f"{'activo' if int(g['activo']) else 'pausado'}")


@r.post("/ajustes/cloud/grupo")
async def tg_grupo_nuevo(request: Request):
    from . import respaldo
    f = await request.form()
    gid = (f.get("chat_id") or "").strip()
    if not gid.lstrip("-").isdigit():
        return _ir("/ajustes/cloud", error="El Chat ID es un número, por ejemplo -1001234567890")
    if e := _no_respaldos(f, gid):
        return _ir("/ajustes/cloud", error=e)
    respaldo.tabla_grupos()
    with engine.begin() as cx:
        d = {"n": (f.get("nombre") or "").strip()[:80] or gid, "g": gid, "r": 1 if f.get("respaldos") else 0, "a": 1 if f.get("alertas") else 0}
        n = cx.execute(text("INSERT IGNORE INTO iw_tg_grupos (nombre, chat_id, respaldos, alertas) VALUES (:n, :g, :r, :a)"), d).rowcount
    if n:
        _log_grupo(request, f"agregado «{d['n']}» ({gid}): " + _recibe({"respaldos": d["r"], "alertas": d["a"], "activo": 1}))
    return _ir("/ajustes/cloud", ok="Grupo agregado" if n else "Ese grupo ya estaba en la lista")


@r.post("/ajustes/cloud/grupo/{gid:int}")
async def tg_grupo_editar(request: Request, gid: int):
    f = await request.form()
    antes = fila("SELECT * FROM iw_tg_grupos WHERE id=:i", i=gid)
    if not antes:
        return _ir("/ajustes/cloud", error="Grupo no encontrado")
    if e := _no_respaldos(f, antes["chat_id"]):
        return _ir("/ajustes/cloud", error=e)
    with engine.begin() as cx:
        cx.execute(text("UPDATE iw_tg_grupos SET nombre=:n, respaldos=:r, alertas=:a, activo=:e WHERE id=:i"),
                   {"n": (f.get("nombre") or "").strip()[:80], "r": 1 if f.get("respaldos") else 0, "a": 1 if f.get("alertas") else 0,
                    "e": 1 if f.get("activo") else 0, "i": gid})
    g = fila("SELECT * FROM iw_tg_grupos WHERE id=:i", i=gid)
    if g and (g["nombre"], _recibe(g)) != (antes["nombre"], _recibe(antes)):
        _log_grupo(request, f"cambiado «{antes['nombre']}» ({g['chat_id']}): {_recibe(antes)} -> "
                   + (f"«{g['nombre']}», " if g["nombre"] != antes["nombre"] else "") + _recibe(g))
    return _ir("/ajustes/cloud", ok="Grupo guardado")


@r.post("/ajustes/cloud/grupo/{gid:int}/probar")
def tg_grupo_probar(request: Request, gid: int):
    from . import respaldo
    g = fila("SELECT * FROM iw_tg_grupos WHERE id=:i", i=gid)
    if not g:
        return _ir("/ajustes/cloud", error="Grupo no encontrado")
    que = " y ".join(x for x, v in (("los respaldos", g["respaldos"]), ("las alertas de routers", g["alertas"])) if v) or "nada (sin opciones marcadas)"
    e = respaldo.tg_texto(f"✅ <b>Inventa ISP</b> conectado a este grupo. Aquí llegarán {que}.", chat=g["chat_id"])
    return _ir("/ajustes/cloud", ok=f"Mensaje de prueba enviado a {g['nombre']}") if not e else _ir("/ajustes/cloud", error=f"Telegram ({g['nombre']}): {e}")


@r.post("/ajustes/cloud/grupo/{gid:int}/eliminar")
def tg_grupo_eliminar(request: Request, gid: int):
    g = fila("SELECT * FROM iw_tg_grupos WHERE id=:i", i=gid)
    if not g:
        return _ir("/ajustes/cloud", error="Grupo no encontrado")
    with engine.begin() as cx:
        cx.execute(text("DELETE FROM iw_tg_grupos WHERE id=:i"), {"i": gid})
    _log_grupo(request, f"quitado «{g['nombre']}» ({g['chat_id']}): tenía {_recibe(g)}")
    return _ir("/ajustes/cloud", ok="Grupo eliminado")


@r.post("/ajustes/cloud/{cid:int}")
async def cloud_guardar(request: Request, cid: int):
    x = fila("SELECT tipo FROM cloud WHERE id=:i", i=cid)
    if not x or x["tipo"] not in NUBES or not NUBES[x["tipo"]][2]:
        return _ir("/ajustes/cloud", error="Servidor cloud no válido")
    f = await request.form()
    _, _, campos, sws = NUBES[x["tipo"]]
    datos = {}
    for k, _et, tipo, _n in campos:
        v = (f.get(k) or "").strip()
        if tipo in ("area", "clave") and not v:
            continue  # se conserva la clave guardada
        datos[k] = v
    for k, _et in sws:
        datos[k] = "on" if f.get(k) else ""
    crud.guardar("cloud", "id", cid, datos)
    return _ir("/ajustes/cloud", ok="Cambios guardados")


@r.get("/ajustes/servidor")
def servidor(request: Request):
    import platform
    lista = [{"k": "Base de datos", "v": valor("SELECT VERSION()")},
             {"k": "Tamaño base de datos", "v": f"{valor('SELECT ROUND(SUM(data_length+index_length)/1048576,1) FROM information_schema.tables WHERE table_schema=DATABASE()')} MB"},
             {"k": "Python", "v": platform.python_version()}, {"k": "Sistema", "v": platform.platform()},
             {"k": "Hora del servidor", "v": valor("SELECT NOW()")}]
    return _pagina(request, "lista.html", titulo="Servidor", pk="k", filas=lista, columnas=[("k", "Dato", ""), ("v", "Valor", "")])


@r.get("/ajustes/freeradius")
def freeradius(request: Request, tab: str = "resumen", desde: str = "", hasta: str = "", q: str = "", chequeos: str = ""):
    """Servidor Freeradius como en MikroWISP: estado y control (reiniciar / detener / modo debug), log del servidor,
    autenticaciones (radpostauth) y sesiones (radacct). Las tablas son las mismas que usaba MikroWISP."""
    from . import radius
    from .finanzas import _barra_rango, _rango_mes
    d, h = _rango_mes(desde, hasta)
    ctx = {"r": radius.resumen(), "est": radius.estado(), "accion": radius.ultima_accion(), "tab": tab, "q": q,
           "auto": radius.ajuste("radius_auto") == "on", "radius_ip": radius.ajuste("radius_ip"), "permitidos": radius.ajuste("radius_permitidos"), "prueba": request.query_params.get("p", "")}
    barra = _barra_rango(d, h).replace("</form>", f'<input type="hidden" name="tab" value="{tab}"></form>')
    if tab == "resumen":
        ctx["nas"] = filas("SELECT n.nasname, n.shortname, s.nodo FROM nas n LEFT JOIN server s ON s.id=n.idserver ORDER BY n.id")
    elif tab == "routers":
        from . import radius_mk
        ctx["routers"] = radius_mk.estado_routers()
        ctx["reglas_proteger"] = radius_mk.reglas_proteger(0, request)
        ctx["reglas_reparar"] = {x["id"]: radius_mk.reglas_reparar(x["id"], request) for x in ctx["routers"]}
    elif tab in ("log", "debug"):
        ctx["lineas"] = radius.leer_log("debug.log" if tab == "debug" else "radius.log", 500, q, chequeos=bool(chequeos))
        ctx["chequeos"] = bool(chequeos)
    elif tab == "auth":
        radius.preparar_tablas()
        ctx["intentos"] = filas("SELECT p.id, p.authdate, p.username, p.reply, p.nasipaddress, s.idcliente, u.nombre, "
                                "COALESCE(sv.nodo, n.shortname, IF(p.nasipaddress LIKE '172.%%' OR p.nasipaddress='127.0.0.1', 'Inventa ISP (prueba)', '')) bras "
                                "FROM radpostauth p LEFT JOIN tblservicios s ON s.pppuser=p.username LEFT JOIN usuarios u ON u.id=s.idcliente "
                                "LEFT JOIN nas n ON n.nasname=p.nasipaddress LEFT JOIN server sv ON sv.id=n.idserver "
                                "WHERE p.authdate >= :d AND p.authdate < DATE_ADD(:h, INTERVAL 1 DAY) ORDER BY p.id DESC LIMIT 3000", d=d, h=h)
        ctx["barra"] = barra
    elif tab == "sesiones":
        ctx["sesiones"] = filas("SELECT a.radacctid, a.username, a.nasipaddress, a.framedipaddress, a.callingstationid, a.acctstarttime, "
                                "a.acctstoptime, a.acctsessiontime, ROUND(a.acctinputoctets/1048576,1) sube, ROUND(a.acctoutputoctets/1048576,1) baja, "
                                "a.acctterminatecause, u.nombre, s.idcliente, COALESCE(sv.nodo, n.shortname, '') bras FROM radacct a "
                                "LEFT JOIN tblservicios s ON s.pppuser=a.username LEFT JOIN nas n ON n.nasname=a.nasipaddress "
                                "LEFT JOIN server sv ON sv.id=n.idserver "
                                "LEFT JOIN usuarios u ON u.id=s.idcliente WHERE a.acctstoptime IS NULL OR (a.acctstarttime >= :d AND "
                                "a.acctstarttime < DATE_ADD(:h, INTERVAL 1 DAY)) ORDER BY a.radacctid DESC LIMIT 3000", d=d, h=h)
        ctx["en_linea"] = valor("SELECT COUNT(*) FROM radacct WHERE acctstoptime IS NULL AND COALESCE(acctupdatetime, acctstarttime) >= NOW() - INTERVAL 15 MINUTE") or 0
        ctx["barra"] = barra
    return _pagina(request, "freeradius.html", **ctx)


@r.get("/ajustes/freeradius/log.txt")
def freeradius_log_txt(tab: str = "log", q: str = "", chequeos: str = ""):
    """Exporta el log completo (con el mismo filtro) como archivo de texto."""
    from datetime import datetime as _dt
    from fastapi.responses import Response
    from . import radius
    nombre = "debug.log" if tab == "debug" else "radius.log"
    txt = "\n".join(radius.leer_log(nombre, 0, q, chequeos=bool(chequeos), todo=True)) + "\n"
    archivo = f"freeradius-{'debug' if tab == 'debug' else 'log'}-{_dt.now():%Y%m%d-%H%M}.txt"
    return Response(txt, media_type="text/plain; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{archivo}"'})


@r.post("/ajustes/freeradius/control")
async def freeradius_control(request: Request):
    from . import radius
    acc = (await request.form()).get("accion") or ""
    if not radius.pedir(acc):
        return _ir("/ajustes/freeradius", error="Acción no válida o servidor sin el servicio de control instalado")
    crud.log(0, int(request.state.op["id"]), f"Freeradius: {acc} solicitado")
    msg = {"reiniciar": "Reiniciando Freeradius…", "detener": "Deteniendo Freeradius…", "iniciar": "Iniciando Freeradius…",
           "debug": "Modo debug por 60 segundos: haz la prueba ahora y luego abre la pestaña Debug"}[acc]
    return _ir("/ajustes/freeradius" + ("?tab=debug" if acc == "debug" else ""), ok=msg)


@r.post("/ajustes/freeradius/sincronizar")
def freeradius_sync(request: Request):
    from . import radius
    x = radius.sincronizar()
    crud.log(0, int(request.state.op["id"]), f"RADIUS sincronizado: {x['usuarios']} usuarios, {x['morosos']} morosos")
    return _ir("/ajustes/freeradius", ok=f"Sincronizado: {x['usuarios']} usuarios, {x['atributos']} atributos, {x['morosos']} morosos, "
               f"{x['routers']} routers" + (f" · {x['duplicados']} usuarios PPPoE repetidos (se tomó el primero)" if x["duplicados"] else ""))


@r.post("/ajustes/freeradius/ajustes")
async def freeradius_ajustes(request: Request):
    f = await request.form()
    lista = (f.get("lista") or "morosos").strip()[:60]
    with engine.begin() as c:
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('radius_lista_morosos', :v)"), {"v": lista})
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('radius_auto', :v)"), {"v": "on" if f.get("auto") else ""})
        c.execute(text("REPLACE INTO iw_ajustes (clave, valor) VALUES ('radius_ip', :v)"), {"v": (f.get("ip") or "").strip()[:45]})
    from . import radius
    radius.guardar_permitidos(f.get("permitidos") or "")
    return _ir("/ajustes/freeradius", ok="Ajustes RADIUS guardados")


@r.post("/ajustes/freeradius/probar")
async def freeradius_probar(request: Request):
    """Prueba real contra FreeRADIUS con el usuario PPPoE de un cliente (Nº de cliente o usuario PPPoE)."""
    import json as _json
    from . import radius
    q = ((await request.form()).get("q") or "").strip()
    s = fila("SELECT s.pppuser, s.ppppass FROM tblservicios s WHERE s.pppuser=:u OR s.idcliente=:i ORDER BY s.id LIMIT 1",
             u=q, i=int(q) if q.isdigit() else -1)
    if not s or not s["pppuser"]:  # usuarios del modo prueba que no están en la base (copiados del router)
        e = fila("SELECT username pppuser, password ppppass FROM iw_radius_espejo WHERE username=:u LIMIT 1", u=q) \
            if valor("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='iw_radius_espejo'") else None
        s = e or s
    if not s or not s["pppuser"]:
        return _ir("/ajustes/freeradius", error="No encontré ese cliente o usuario PPPoE")
    res = radius.probar(s["pppuser"], s["ppppass"] or "")
    res["usuario"] = s["pppuser"]
    return RedirectResponse("/ajustes/freeradius?p=" + quote(_json.dumps(res, ensure_ascii=False)), status_code=303)


# ---------------------------------------------------------------- Probar configuración de correo
@r.post("/ajustes/correo/probar")
async def correo_probar(request: Request):
    """Envía un correo de prueba a la propia cuenta configurada (Usuario/Correo) con los datos del formulario."""
    import smtplib
    import ssl
    from email.message import EmailMessage
    from fastapi.responses import JSONResponse
    f = await request.form()
    guardado = crud.ajustes_leer(["correo_pass", "correo_host", "correo_port", "correo_user", "correo_secure", "correo_aun"])
    g = lambda k: (f.get(k) or "").strip() or (guardado.get(k) or "")  # noqa: E731
    host, usuario, seg = g("correo_host"), g("correo_user"), g("correo_secure") or "ssl"
    clave = (f.get("correo_pass") or "") or guardado.get("correo_pass") or ""
    try:
        puerto = int(g("correo_port") or (465 if seg == "ssl" else 587))
    except ValueError:
        return JSONResponse({"estado": "error", "salida": "El puerto no es válido"})
    if (f.get("correo_autentificacion") or "0") == "1":
        return JSONResponse({"estado": "error", "salida": "La prueba con OAuth2 Google aún no está disponible; usa Usuario y Contraseña"})
    if not host or not usuario:
        return JSONResponse({"estado": "error", "salida": "Completa Host/servidor y Usuario/Correo"})
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = "Prueba de configuración - Inventa ISP", usuario, usuario
    msg.set_content("Este es un correo de prueba enviado desde Inventa ISP (Ajustes > Servidor de correo).")
    msg.add_alternative("<p>Este es un correo de prueba enviado desde <b>Inventa ISP</b> (Ajustes &gt; Servidor de correo).</p>" +
                        (f.get("correo_firma") or ""), subtype="html")
    try:
        ctx = ssl.create_default_context()
        if seg == "ssl":
            srv = smtplib.SMTP_SSL(host, puerto, timeout=20, context=ctx)
        else:
            srv = smtplib.SMTP(host, puerto, timeout=20)
            srv.ehlo()
            if seg == "tls":
                srv.starttls(context=ctx)
                srv.ehlo()
        with srv:
            if (g("correo_aun") or "true") == "true":
                srv.login(usuario, clave)
            srv.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        return JSONResponse({"estado": "error", "salida": f"El servidor rechazó el usuario o la contraseña ({e.smtp_code})"})
    except (smtplib.SMTPException, OSError) as e:
        return JSONResponse({"estado": "error", "salida": f"No se pudo enviar: {type(e).__name__}: {str(e)[:200]}"})
    return JSONResponse({"estado": "ok", "salida": f"Correo de prueba enviado a {usuario}"})


@r.get("/logo/{cual}")
def logo(cual: str):
    """Logo subido en Ajustes > General (o el de fábrica si no hay)."""
    import os as _os
    from fastapi.responses import FileResponse
    cual = "factura" if cual == "factura" else "principal"
    ruta = f"/archivos/logos/{cual}.png"
    if _os.path.isfile(ruta):
        return FileResponse(ruta, headers={"Cache-Control": "max-age=300"})
    base = Path(__file__).parent / "static"
    return FileResponse(base / ("images/logofactura.png" if cual == "factura" else "logo.png"))
