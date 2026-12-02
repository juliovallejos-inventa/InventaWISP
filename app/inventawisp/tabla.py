"""Orden (asc/desc) y filtros por columna hechos en el servidor, para las listas paginadas
(como las tablas de MikroWISP). Cada columna: clave -> (expresión para filtrar, expresión para ordenar)."""


def servidor(request, cols: dict, defecto: str, dir_def: str = "desc"):
    q = request.query_params
    cond, p, fc = [], {}, {}
    for k, (filtro, _) in cols.items():
        v = (q.get("c_" + k) or "").strip()
        if v and filtro:
            cond.append(f"{filtro} LIKE :c_{k}")
            p["c_" + k] = f"%{v}%"
            fc[k] = v
    orden = q.get("orden") if q.get("orden") in cols else defecto
    d = q.get("dir") if q.get("dir") in ("asc", "desc") else dir_def
    return cond, p, f"{cols[orden][1]} {d}", {"orden": orden, "dir": d, "fc": fc}
