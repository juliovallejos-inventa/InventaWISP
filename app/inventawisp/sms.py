"""SMS a clientes y al personal. `encolar` deja el SMS en smsmensajes como 'pendiente' (igual que MikroWISP);
el envío real por el gateway genérico se activa cuando se configure su formato (Ajustes › SMS)."""
from datetime import datetime

from sqlalchemy import text

from .db import engine


def encolar(cliente: int, numero: str, mensaje: str) -> int:
    ahora = datetime.now()
    with engine.begin() as c:
        return c.execute(text("INSERT INTO smsmensajes (user, enviado, ndestino, stado, mensaje, proveedor, error, adjunto, creado, w, archivo) "
                              "VALUES (:u, :a, :n, 'pendiente', :m, 3, '', '', :a, 0, '')"),
                         {"u": cliente, "a": ahora, "n": numero, "m": mensaje}).lastrowid
