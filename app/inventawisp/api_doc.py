"""Módulos › API: documentación de la API (compatible con MikroWISP v1, mikrowisp.docs.apiary.io) tal como la implementa
InventaWISP (api.py). Cada método: POST {URL}/api/v1/<Método> con cuerpo JSON que incluye "token"."""
from fastapi import APIRouter, Request

from .db import filas, valor

r = APIRouter()

# (nombre, tipo, obligatorio, descripción)
T = ("token", "string", True, "Token API del operador (Ajustes › Gestión personal › editar › Token API, con «Activar acceso API»)")

DOC = [
    ("Facturas", [
        ("GetInvoices", "Lista facturas con filtros (25 por página).",
         [T, ("estado", "int", False, "0 = pagadas, 1 = no pagadas, 2 = anuladas"), ("idcliente", "int", False, "ID del cliente"),
          ("fechapago", "date", False, "Fecha de pago exacta (YYYY-MM-DD)"), ("formapago", "string", False, "Forma de pago (ej. BCP)"),
          ("limit", "int", False, "Registros por página (por defecto 25)"), ("pagina", "int", False, "Página, empieza en 0")],
         {"token": "TU_TOKEN", "estado": 1, "idcliente": 85},
         {"estado": "exito", "facturas": [{"id": 15556, "legal": 0, "idcliente": 85, "emitido": "2023-07-24", "vencimiento": "2023-08-01",
                                           "total": "69.00", "estado": "vencido", "cobrado": "0.00", "impuesto": "10.53", "fechapago": "",
                                           "subtotal": "58.47", "subtotal2": "S/. 58.47", "total2": "S/. 69.00", "impuesto2": "S/. 10.53",
                                           "formapago": ""}]}),
        ("GetInvoice", "Detalle de una factura.", [T, ("idfactura", "int", True, "Nº de factura")],
         {"token": "TU_TOKEN", "idfactura": 63875}, {"estado": "exito", "factura": {"id": 63875, "total": "69.00", "estado": "pagado", "...": "..."}}),
        ("CreateInvoice", "Crea una factura con los servicios del cliente (emitida hoy).",
         [T, ("idcliente", "int", True, "ID del cliente"), ("vencimiento", "date", True, "Fecha de vencimiento YYYY-MM-DD")],
         {"token": "TU_TOKEN", "idcliente": 85, "vencimiento": "2027-01-01"},
         {"estado": "exito", "idfactura": 65210, "mensaje": "Nueva factura de servicios creado vía API - Factura ID: 65210"}),
        ("PaidInvoice", "Registra el pago de una factura (total). Si el cliente queda sin deuda y estaba suspendido, se activa.",
         [T, ("idfactura", "int", True, "Nº de factura"), ("pasarela", "string", True, "Forma de pago (ej. BCP, Yape)"),
          ("cantidad", "decimal", False, "Monto pagado; debe cubrir el total"), ("idtransaccion", "string", False, "Nº de operación"),
          ("comision", "decimal", False, "Comisión cobrada"), ("fecha", "datetime", False, "Fecha del pago YYYY-MM-DD HH:MM:SS (por defecto ahora)")],
         {"token": "TU_TOKEN", "idfactura": 65103, "pasarela": "BCP", "cantidad": 75, "idtransaccion": "3893430"},
         {"estado": "exito", "mensaje": "Pago registrado correctamente."}),
        ("PromesaPago", "Registra una promesa de pago (máximo 20 días).",
         [T, ("idfactura", "int", True, "Nº de factura no pagada"), ("fechalimite", "date", True, "Fecha límite YYYY-MM-DD"),
          ("descripcion", "string", False, "Comentario")],
         {"token": "TU_TOKEN", "idfactura": 65103, "fechalimite": "2026-12-10", "descripcion": "Paga el viernes"},
         {"estado": "exito", "mensaje": "Promesa de pago registrado correctamente."}),
        ("DeleteInvoice", "Elimina una factura NO pagada.", [T, ("idfactura", "int", True, "Nº de factura")],
         {"token": "TU_TOKEN", "idfactura": 65210}, {"estado": "exito", "mensaje": "Factura eliminado correctamente."}),
        ("DeleteTransaccion", "Elimina los pagos de una factura y la deja como no pagada.", [T, ("factura", "int", True, "Nº de factura")],
         {"token": "TU_TOKEN", "factura": 65103}, {"estado": "exito", "mensaje": "Pago eliminado correctamente."}),
        ("ReportesPago", "Reportes de pago enviados por el cliente desde el portal.",
         [T, ("idcliente", "int", True, "ID del cliente"), ("estado", "int", True, "Estado del reporte (1 = pendiente)")],
         {"token": "TU_TOKEN", "idcliente": 85, "estado": 1}, {"estado": "exito", "reportes": [{"id": 1, "total": "69.00", "transaccion": "123456", "...": "..."}]}),
    ]),
    ("Clientes", [
        ("NewUser", "Registra un cliente nuevo (ACTIVO).",
         [T, ("nombre", "string", True, "Nombre completo"), ("cedula", "string", False, "DNI / RUC"), ("correo", "string", False, "Email"),
          ("telefono", "string", False, "Teléfono"), ("movil", "string", False, "Celular"), ("direccion_principal", "string", False, "Dirección")],
         {"token": "TU_TOKEN", "nombre": "JUAN PEREZ", "cedula": "12345678", "movil": "987654321"},
         {"estado": "exito", "mensaje": "El cliente fué registrado correctamente.", "idcliente": 4321}),
        ("GetClientsDetails", "Datos del cliente con sus servicios y deuda. Busca por idcliente, teléfono o cédula.",
         [T, ("idcliente", "int", False, "ID del cliente"), ("telefono", "string", False, "Teléfono o celular"), ("cedula", "string", False, "DNI / RUC")],
         {"token": "TU_TOKEN", "cedula": "43000732"},
         {"estado": "exito", "datos": [{"id": 85, "nombre": "…", "estado": "SUSPENDIDO", "servicios": [{"id": 1, "perfil": "FTTH_60Mbps", "costo": "69.00", "...": "..."}],
                                        "facturacion": {"facturas_nopagadas": 2, "total_facturas": "138.00"}}]}),
        ("UpdateUser", "Actualiza datos del cliente (nombre, correo, telefono, movil, cedula, codigo, direccion_principal).",
         [T, ("idcliente", "int", True, "ID del cliente"), ("datos", "object", True, "Campos a cambiar")],
         {"token": "TU_TOKEN", "idcliente": 85, "datos": {"movil": "987654321"}}, {"estado": "exito", "mensaje": "Datos actualizados correctamente."}),
        ("ActiveService", "Activa al cliente.", [T, ("idcliente", "int", True, "ID del cliente")],
         {"token": "TU_TOKEN", "idcliente": 85}, {"estado": "exito", "mensaje": "Cliente Activado correctamente."}),
        ("SuspendService", "Suspende al cliente.", [T, ("idcliente", "int", True, "ID del cliente")],
         {"token": "TU_TOKEN", "idcliente": 85}, {"estado": "exito", "mensaje": "Cliente Suspendido correctamente."}),
    ]),
    ("Instalaciones", [
        ("NewPreRegistro", "Registra una solicitud de instalación (pre-registro).",
         [T, ("cliente", "string", True, "Nombre"), ("cedula", "string", True, "DNI / RUC"), ("direccion", "string", True, "Dirección"),
          ("telefono", "string", False, "Teléfono"), ("movil", "string", False, "Celular"), ("email", "string", False, "Email"),
          ("notas", "string", False, "Notas"), ("fecha_instalacion", "datetime", False, "Fecha propuesta")],
         {"token": "TU_TOKEN", "cliente": "ANA RUIZ", "cedula": "45678912", "direccion": "Av. Balta 123", "movil": "912345678"},
         {"estado": "exito", "idregistro": 812, "mensaje": "Operación exitosa."}),
        ("ListInstall", "Lista instalaciones (hasta 500).", [T, ("estado", "string", False, "PENDIENTE, INSTALADO…"), ("cedula", "string", False, "DNI / RUC")],
         {"token": "TU_TOKEN", "estado": "PENDIENTE"}, {"estado": "exito", "instalaciones": [{"id": 812, "cliente": "ANA RUIZ", "...": "..."}],
                                                        "mensaje": "Se ha encontrado 1  Registros."}),
    ]),
    ("Tickets", [
        ("NewTicket", "Abre un ticket de soporte.",
         [T, ("idcliente", "int", True, "ID del cliente"), ("asunto", "string", True, "Asunto"), ("contenido", "string", True, "Mensaje"),
          ("dp", "int", False, "Departamento (por defecto 1)"), ("solicitante", "string", False, "Quién lo pide"),
          ("fechavisita", "date", True, "Fecha de visita YYYY-MM-DD"), ("turno", "string", True, "MAÑANA / TARDE"), ("agendado", "string", True, "Agendado por")],
         {"token": "TU_TOKEN", "idcliente": 85, "asunto": "Sin internet", "contenido": "No navega desde ayer", "fechavisita": "2026-12-04",
          "turno": "MAÑANA", "agendado": "API"}, {"estado": "exito", "idticket": "2777", "mensaje": "Ticket Registrado correctamente."}),
        ("CloseTicket", "Cierra un ticket.", [T, ("idticket", "int", True, "Nº de ticket"), ("motivo_cierre", "string", False, "Motivo")],
         {"token": "TU_TOKEN", "idticket": 2777, "motivo_cierre": "Resuelto"}, {"estado": "exito", "mensaje": "Ticket cerrado correctamente."}),
        ("ListTicket", "Tickets de un cliente con totales por estado.", [T, ("idcliente", "int", True, "ID del cliente")],
         {"token": "TU_TOKEN", "idcliente": 85}, {"estado": "exito", "mensaje": "Operación exitosa.",
                                                   "data": {"abiertos": 1, "cerrados": 3, "respondidos": 0, "respuesta_cliente": 0, "tickets": ["..."]}}),
    ]),
    ("Mensajería y red", [
        ("NewSMS", "Deja un SMS en la cola para el celular del cliente.", [T, ("idcliente", "int", True, "ID del cliente"), ("mensaje", "string", True, "Texto")],
         {"token": "TU_TOKEN", "idcliente": 85, "mensaje": "Su recibo vence mañana"}, {"estado": "exito", "mensaje": "SMS generado correctamente."}),
        ("GetRouters", "Routers registrados.", [T, ("id", "int", False, "ID del router (-1 o vacío = todos)")],
         {"token": "TU_TOKEN"}, {"estado": "exito", "routers": [{"id": 1, "nombre": "POP_Orrego", "ip": "…", "estado": "…"}]}),
        ("GetMonitoreo", "Equipos de monitoreo (emisores).", [T, ("id", "int", False, "ID del equipo (-1 o vacío = todos)")],
         {"token": "TU_TOKEN"}, {"estado": "exito", "equipos": [{"id": 1, "nombre": "…", "ip": "…", "estado": "…"}]}),
    ]),
    ("ONU (InventaOLT)", [
        ("BuscarServicioOnu", "Servicios que corresponden a una ONU: por usuario PPPoE (exacto o sin @…), o por DNI/RUC.",
         [T, ("pppoe", "string", False, "Usuario PPPoE de la ONU"), ("cedula", "string", False, "DNI o RUC"), ("nombre", "string", False, "Nombre de la ONU")],
         {"token": "TU_TOKEN", "pppoe": "47001515@ftth"},
         {"estado": "exito", "servicios": [{"idservicio": 4194, "idcliente": 3807, "nombre": "…", "pppuser": "47001515@ftth", "plan": "600 Mbps - 150 Soles"}]}),
        ("RegistrarOnu", "Vincula la ONU (serie) con el servicio del cliente. Sin idservicio busca por pppoe/cedula y exige un único resultado.",
         [T, ("sn", "string", True, "Serie de la ONU"), ("idservicio", "int", False, "ID del servicio"), ("pppoe", "string", False, "Usuario PPPoE"),
          ("cedula", "string", False, "DNI o RUC"), ("modo", "string", False, "INTERNET o INTERNET + CATV")],
         {"token": "TU_TOKEN", "sn": "TPLGCFAC9040", "pppoe": "47001515@ftth", "modo": "INTERNET"},
         {"estado": "exito", "mensaje": "ONU registrada en InventaWISP.", "sn": "TPLGCFAC9040", "servicio_id": 4194, "idcliente": 3807, "modo": "INTERNET"}),
        ("QuitarOnu", "Quita el vínculo de la ONU con su cliente.", [T, ("sn", "string", True, "Serie de la ONU")],
         {"token": "TU_TOKEN", "sn": "TPLGCFAC9040"}, {"estado": "exito", "mensaje": "Vínculo quitado."}),
    ]),
]

ERRORES = [("401", "Token no válido o acceso API desactivado", "El token no existe, el operador está desactivado o no tiene «Activar acceso API»."),
           ("200", "Método '<nombre>' no existe", "El nombre del método va con mayúsculas y minúsculas tal cual (GetInvoices)."),
           ("200", "Datos incompletos o no válidos: …", "Falta un campo obligatorio o tiene otro formato."),
           ("200", "El cuerpo debe ser JSON", "Envía Content-Type: application/json y un objeto JSON.")]


@r.get("/modulos/api")
def ver(request: Request):
    from .main import pagina
    base = (valor("SELECT valor FROM iw_ajustes WHERE clave='sistema_url'") or "").rstrip("/") or f"{request.url.scheme}://{request.url.netloc}"
    ops = filas("SELECT id, username, nombre, estado, (token_api<>'') con_token FROM login WHERE api=1 ORDER BY id")
    return pagina(request, "api_doc.html", doc=DOC, errores=ERRORES, base=base, ops=ops,
                  total=sum(len(m) for _, m in DOC))
