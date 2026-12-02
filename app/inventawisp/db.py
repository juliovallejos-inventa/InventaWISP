"""Conexión a la base Mikrowisp6 (MariaDB)."""
import os

from sqlalchemy import create_engine, text

engine = create_engine(
    os.environ.get("DB_URL", "mysql+pymysql://inventawisp@127.0.0.1:3306/Mikrowisp6?charset=utf8mb4"),
    pool_pre_ping=True,
    pool_recycle=3600,
)


def filas(sql: str, **params) -> list[dict]:
    with engine.connect() as c:
        return [dict(r._mapping) for r in c.execute(text(sql), params)]


def fila(sql: str, **params) -> dict | None:
    r = filas(sql, **params)
    return r[0] if r else None


def valor(sql: str, **params):
    with engine.connect() as c:
        return c.execute(text(sql), params).scalar()
